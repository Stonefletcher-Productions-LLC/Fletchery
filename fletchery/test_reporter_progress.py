"""Read-only PR check progress from the job's own reserved checkout."""
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import reporter


class CheckObservations(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = int(time.time())
        self.acquired = self.now - 3600
        self.lease = {"workspaces": [str(self.root)], "acquiredUtc": self.iso(self.acquired)}

    @staticmethod
    def iso(stamp):
        return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def write(self, name, stamp, content=b"private log data"):
        path = self.root / "Saved" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        os.utime(path, (stamp, stamp))

    def latest(self):
        return reporter.latest_check_output(self.lease, self.now)

    def test_photo_count_tracks_written_images_and_gives_way_to_import(self):
        self.write("Logs/BuildTown_City.log", self.now - 500)
        self.write("LSHomeCardShots/City.log", self.now - 310)
        self.write("LSHomeCardShots/T_UI_Home_City_old.png", self.acquired - 10)
        self.write("LSHomeCardShots/T_UI_Home_City_future.png", self.now + 10)
        self.write("LSHomeCardShots/T_UI_Home_City_empty.png", self.now - 1, b"")
        self.write("LSHomeCardShots/T_UI_Home_Other_3.png", self.now - 1)
        self.write("LSHomeCardShots/T_UI_Home_City_A.png", self.now - 304)
        self.write("LSHomeCardShots/T_UI_Home_City_B.png", self.now - 300)
        self.assertEqual(self.latest(), {"label": "City home-selection photos (2 photos saved)",
                                         "at": self.iso(self.now - 300)})
        self.write("Logs/ImportHomeShots.log", self.now - 2)
        self.assertEqual(self.latest()["label"], "Importing home-selection photos")

    def test_scenario_output_ignores_archived_retries_and_other_reservations(self):
        self.write("LSFlowTest/flow_20261119_100000/Ava.log", self.acquired - 30)
        self.write("LSFlowTest/RunFlowTest_attempt1_flow_20261119_100000/Ben.log", self.now - 1)
        self.write("Logs/checks.log", self.now - 1)
        self.assertIsNone(self.latest())
        self.write("LSFourPlayerSmoke/four_123/Dana.log", self.now - 12)
        self.assertEqual(self.latest(), {"label": "Testing a four-player game", "at": self.iso(self.now - 12)})


class RunnerUpload(unittest.TestCase):
    job = "00000000-0000-0000-0000-000000000001"
    step = "00000000-0000-0000-0000-000000000002"
    mirror = "00000000-0000-0000-0000-000000000003"
    marker = "Holding the PC for PR check #12 (GitHub run 345): Tools\\CI\\PrCheckJob.ps1"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.pages = self.root / "_diag" / "pages"
        self.pages.mkdir(parents=True)
        self.now = int(time.time())
        self.lease = {"workspaces": [str(self.root)], "acquiredUtc": self.iso(-300),
                      "purpose": "PR check #12 (GitHub run 345): Tools\\CI\\PrCheckJob.ps1"}
        self.runner = reporter.RunnerLogProgress(str(self.root))

    def iso(self, offset):
        return datetime.fromtimestamp(self.now + offset, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def page(self, step, number, rows, partial=""):
        path = self.pages / f"{self.job}_{step}_{number}.log"
        data = "".join(f"{self.iso(offset)} {message}\r\n" for offset, message in rows)
        path.write_bytes((data + partial).encode())
        return path

    def latest(self, offset=0):
        return reporter.latest_check_output(self.lease, self.now + offset, self.runner)

    def test_mirrors_partial_records_measured_eta_and_rotation(self):
        anchor = self.page(self.step, 1, [(-300, self.marker), (-80, "uploaded 40 of 200"),
                                          (-60, "uploaded 80 of 200")])
        duplicate = self.page(self.mirror, 1, [(-300, self.marker), (-79.999, "uploaded 40 of 200"),
                                                (-59.999, "uploaded 80 of 200")])
        page2 = self.page(self.step, 2, [(-40, "uploaded 120 of 200")], self.iso(-5) + " uploaded 160 of 20")
        self.assertEqual(self.latest()["upload"], {"done": 120, "total": 200, "eta_seconds": 40})
        anchor.unlink()
        duplicate.unlink()
        page2.unlink()
        stale = self.latest(200)
        self.assertEqual(stale["upload"], {"done": 120, "total": 200, "eta_seconds": None})
        self.assertEqual(stale["at"], CheckObservations.iso(self.now - 40))
        self.page(self.step, 3, [(201, "uploaded 200 of 200")])
        finished = self.latest(201)
        self.assertEqual(finished["label"], "Uploaded generated assets")
        self.assertEqual(finished["upload"]["eta_seconds"], 0)
        self.page(self.step, 4, [(202, "== Game scenarios and navigation mapped to the paths (RunAllTests -Set Auto)")])
        self.assertNotIn("upload", self.latest(202))
        saved = self.root / "Saved" / "Logs" / "Specs.log"
        saved.parent.mkdir(parents=True)
        saved.touch()
        os.utime(saved, (self.now + 203, self.now + 203))
        self.assertEqual(self.latest(203)["label"], "Automation specs")

    def test_exact_lease_and_stream_required_and_no_old_state_after_handoff(self):
        self.page(self.step, 1, [(-300, self.marker.replace("345", "3456")), (-10, "uploaded 40 of 90")])
        self.page(self.mirror, 1, [(-600, self.marker), (-10, "uploaded 80 of 90")])
        self.assertIsNone(self.latest())
        self.page(self.step, 1, [(-300, self.marker), (-6, "LFS: 90 file(s) to upload, in batches of 40.")])
        self.assertEqual(self.latest()["upload"], {"done": 0, "total": 90, "eta_seconds": None})
        self.page(self.step, 2, [(-5, "::error::LFS upload kept failing at file 40 of 90. Nothing was pushed.")])
        self.assertEqual(self.latest()["label"], "Generated asset upload failed")
        self.lease["acquiredUtc"] = self.iso(-4)
        self.assertIsNone(self.latest())


class PipelineProgress(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = int(time.time())
        self.acquired = self.now - 3600
        self.lease = {"workspaces": [str(self.root)], "acquiredUtc": CheckObservations.iso(self.acquired),
                      "purpose": "PR check 6afd070300f (GitHub run 49312173903): Tools\\CI\\PrCheckJob.ps1"}

    def write(self, rel, stamp, text):
        path = self.root / "Saved" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.utime(path, (stamp, stamp))

    def test_mesh_counts_are_distinct_finished_and_scoped_to_newest_import(self):
        def marker(delta, text):
            stamp = datetime.fromtimestamp(self.now + delta, timezone.utc).strftime("%Y.%m.%d-%H.%M.%S:000")
            return f"[{stamp}][  2]LogPython: {text}\n"
        hair = marker(-10, "HAIR_LOD1 Hair_A lods=4 triangles=123")
        self.write("Logs/ImportHair-" + "a"*32 + ".log", self.now - 8, hair + hair +
                   marker(-3601, "HAIR_LOD1 Hair_B lods=4 triangles=456") +
                   marker(-8, "HAIR_LOD1 Hair_C lods=4 triangles=90").rstrip())
        result = reporter.pipeline_progress(self.lease, self.now)
        self.assertEqual(result["meshes"], {"label": "Hair import", "done": 1, "total": 0,
                                           "at": reporter._iso_utc(self.now - 10)})
        self.write("Logs/BuildSilhouetteLods.log", self.now - 3, marker(-6, "SILHOUETTE_LOD_TOTAL meshes=7") +
                   marker(-4, "SILHOUETTE_LOD SKM_Shirt ok=True verts=[]") +
                   marker(-3, "SILHOUETTE_LOD SKM_Pants ok=False verts=[]"))
        mesh = reporter.pipeline_progress(self.lease, self.now)["meshes"]
        self.assertEqual((mesh["done"], mesh["total"]), (1, 7))
        lod = marker(-2, "SILHOUETTE_LOD SKM_Style ok=True verts=[]")
        self.write("Logs/BuildHairLods.log", self.now - 2, lod)
        self.assertEqual(reporter.pipeline_progress(self.lease, self.now)["meshes"]["label"], "Hair detail levels")
        self.write("Logs/BuildHairLods.log", self.now - 1, lod + "]Log file closed, ...\n")
        self.assertIsNone(reporter.pipeline_progress(self.lease, self.now))
        self.write("Logs/ImportSilhouetteWardrobe.log", self.now, "starting\n")
        self.assertIsNone(reporter.pipeline_progress(self.lease, self.now))

    def test_parses_checks_log_and_specs_early_failure_and_real_stall(self):
        t_build = CheckObservations.iso(self.now - 1800)
        t_val = CheckObservations.iso(self.now - 900)
        self.write("Logs/checks.log", self.now - 900,
                   f"[{t_build}] PEAK  Build LifeShareEditor Development: step working set 8718 MB, step commit 6485 MB (its own processes); system commit peak 74846 MB (whole machine)\n"
                   f"[{t_val}] PEAK  ValidateData: step working set 11973 MB, step commit 15882 MB (its own processes); system commit peak 88157 MB (whole machine)\n")
        ue = lambda delta: datetime.fromtimestamp(self.now + delta, timezone.utc).strftime("%Y.%m.%d-%H.%M.%S:000")
        specs_text = (
            f"[{ue(-600)}][ 15]LogAutomationCommandLine: Display: Found 3223 automation tests based on 'LifeShare'\n"
            f"[{ue(-580)}][ 20]LogAutomationController: Display: Test Started. Name={{FastSpec}} Path={{LifeShare.FastSpec}}\n"
            f"[{ue(-579)}][ 21]LogAutomationController: Display: Test Completed. Result={{Success}} Name={{FastSpec}} Path={{LifeShare.FastSpec}}\n"
            f"[{ue(-550)}][ 42]LogAutomationController: Display: Test Started. Name={{TerrainStrokePreview}} Path={{LifeShare.Perf.TerrainStrokePreview}}\n"
            f"[{ue(-548)}][ 42]LogAutomationController: Error: Test Completed. Result={{Fail}} Name={{TerrainStrokePreview}} Path={{LifeShare.Perf.TerrainStrokePreview}}\n"
            f"[{ue(-548)}][ 42]LogAutomationController: Error: height commit rebuilds collision [E:\\lifeshare-scratch\\Source\\LSTests\\Private\\LSTerrainStrokePreviewSpec.cpp(57)]\n"
            f"[{ue(-420)}][947]LogAutomationController: Display: Test Started. Name={{LotLayout}} Path={{LifeShare.Town.LotLayout}}\n"
            f"[{ue(-5)}][947]LogAudioMixer: Display: Audio Buffer Underrun (starvation) detected. InstanceID=1\n"
        )
        self.write("Logs/Specs.log", self.now - 5, specs_text)
        pipe = reporter.pipeline_progress(self.lease, self.now)
        self.assertIsNotNone(pipe)
        self.assertEqual([p["name"] for p in pipe["phases"]], ["Build LifeShareEditor Development", "ValidateData"])
        self.assertEqual(pipe["phases"][1]["sys_gb"], 86.1)
        sp = pipe["specs"]
        self.assertEqual((sp["total"], sp["passed"], sp["failed"]), (3223, 1, 1))
        self.assertEqual(sp["current"], "LotLayout")
        self.assertGreaterEqual(sp["stalled_s"], 400)
        self.assertEqual(sp["failures"][0]["name"], "TerrainStrokePreview")
        self.assertIn("Source\\LSTests\\Private\\LSTerrainStrokePreviewSpec.cpp(57)", sp["failures"][0]["error"])
        self.assertIsNotNone(reporter._PR_RUN.search(self.lease["purpose"]))

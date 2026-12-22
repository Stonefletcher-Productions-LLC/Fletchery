"""Read-only PR check progress from the job's own reserved checkout."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

os.environ["ProgramData"] = tempfile.mkdtemp(prefix="fletchery-test-")   # never this machine's own queue setting
for _name in [n for n in os.environ if n.startswith(("FLETCHERY_QUEUE_", "LS_"))]:
    del os.environ[_name]
sys.path.insert(0, str(Path(__file__).parent))
import reporter


WORDS = {
    "outputs": {"Logs/BuildTown_City.log": "Building the City map", "Logs/ImportHomeShots.log": "Importing home-selection photos",
                "Logs/ImportEnvironment.log": "Environment import", "../outside.log": "never read"},
    "counts": [{"folder": "HomeShots", "prefix": "T_UI_Home_City_", "suffix": ".png", "noun": "photo", "log": "City.log",
                "label": "City home-selection photos"}],
    "runs": [{"folder": "FlowTest", "prefix": "flow_", "label": "Testing the menus", "files": ["Ava.log", "Ben.log"]},
             {"folder": "FourPlayer", "prefix": "four_", "label": "Testing a four-player game", "files": ["Dana.log"]}]}


class CheckObservations(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = int(time.time())
        self.acquired = self.now - 3600
        self.lease = {"workspaces": [str(self.root)], "acquiredUtc": self.iso(self.acquired)}
        self.words = self.root / ".fletchery" / "progress.json"
        self.words.parent.mkdir()
        self.words.write_text(json.dumps(WORDS), encoding="utf-8")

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
        self.write("HomeShots/City.log", self.now - 310)
        self.write("HomeShots/T_UI_Home_City_old.png", self.acquired - 10)
        self.write("HomeShots/T_UI_Home_City_future.png", self.now + 10)
        self.write("HomeShots/T_UI_Home_City_empty.png", self.now - 1, b"")
        self.write("HomeShots/T_UI_Home_Other_3.png", self.now - 1)
        self.write("HomeShots/T_UI_Home_City_A.png", self.now - 304)
        self.write("HomeShots/T_UI_Home_City_B.png", self.now - 300)
        self.assertEqual(self.latest(), {"label": "City home-selection photos (2 photos saved)",
                                         "at": self.iso(self.now - 300)})
        self.write("Logs/ImportHomeShots.log", self.now - 2)
        self.assertEqual(self.latest()["label"], "Importing home-selection photos")

    def test_scenario_output_ignores_archived_retries_and_other_reservations(self):
        self.write("FlowTest/flow_20261119_100000/Ava.log", self.acquired - 30)
        self.write("FlowTest/RunFlowTest_attempt1_flow_20261119_100000/Ben.log", self.now - 1)
        self.write("Logs/checks.log", self.now - 1)
        self.assertIsNone(self.latest())
        self.write("FourPlayer/four_123/Dana.log", self.now - 12)
        self.assertEqual(self.latest(), {"label": "Testing a four-player game", "at": self.iso(self.now - 12)})


    def test_the_words_are_the_projects_own_and_bounded(self):
        self.write("Logs/ImportEnvironment.log", self.now - 5)
        self.assertEqual(self.latest()["label"], "Environment import")
        words = reporter.progress_words(self.root)
        self.assertNotIn("../outside.log", words["outputs"])
        for bad in ("[]", "{", '{"outputs": 3, "runs": [1, {"folder": "../x"}], "counts": [{}]}'):
            self.words.write_text(bad + " ", encoding="utf-8")
            self.assertEqual(reporter.progress_words(self.root), {"outputs": {}, "runs": [], "counts": []}, bad)
        self.words.unlink()
        self.assertIsNone(self.latest())                      # no words: the run shows without a step
        other = self.root / "words.json"
        other.write_text(json.dumps(WORDS), encoding="utf-8")  # reporter.json "progressFile", for older branches
        self.assertEqual(reporter.latest_check_output(self.lease, self.now, None, str(other))["label"], "Environment import")


class QueueReport(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cfg = {"leaseFile": str(self.root / "heavy.json"), "disks": [], "keyFile": "k", "coordinator": "x",
                    "machine": "m", "claudeSessions": False}

    def test_a_queue_that_cannot_be_read_never_looks_free(self):
        self.assertIsNone(reporter.Reporter(self.cfg).collect()["lease"])
        (self.root / "heavy.json").write_text('{"owner', encoding="utf-8")
        got = reporter.Reporter(self.cfg).collect()
        self.assertTrue(got["busy"])
        self.assertIn("cannot be read", got["lease"]["purpose"])
        (self.root / "heavy.json").write_text("{}", encoding="utf-8")
        self.assertTrue(reporter.Reporter(self.cfg).collect()["busy"])

    @unittest.skipUnless(os.name == "nt", "queue.json is a Windows machine's")
    def test_a_machine_nobody_set_up_never_looks_free(self):
        del self.cfg["leaseFile"]
        got = reporter.Reporter(self.cfg).collect()
        self.assertTrue(got["busy"])
        self.assertIn("not set up", got["lease"]["purpose"])
        self.cfg["leaseFile"] = ""                              # it says it has no queue
        self.assertIsNone(reporter.Reporter(self.cfg).collect()["lease"])

    def test_it_says_which_project_holds_and_waits(self):
        (self.root / "heavy.json").write_text(json.dumps({"owner": "local", "pid": os.getpid(), "purpose": "nightly",
                                                          "project": "Harbor", "acquiredUtc": "2026-01-01T00:00:00Z"}), encoding="utf-8")
        (self.root / "heavy.queue").mkdir()
        (self.root / "heavy.queue" / "2-20260101T0000000000000Z-ab.json").write_text(json.dumps({"purpose": "bake", "project": "Quarry"}))
        got = reporter.Reporter(self.cfg).collect()
        self.assertEqual((got["lease"]["project"], [q["project"] for q in got["queue"]]), ("Harbor", ["Quarry"]))


class JobProgress(unittest.TestCase):
    """What the job that holds the machine is doing (jobwatch.py), for any job, not only a PR check."""
    def setUp(self):
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.log = self.root / "work" / "Logs" / "Bake-1.log"
        self.log.parent.mkdir(parents=True)
        self.log.write_text("TILE one\nTILE two\nTILE two\nprivate words\n", encoding="utf-8")
        self.cfg = {"leaseFile": str(self.root / "heavy.json"), "disks": [], "keyFile": "k", "coordinator": "x",
                    "machine": "m", "claudeSessions": False,
                    "progress": [{"stage": "Bake tiles", "file": "Bake*.log", "folder": "Logs", "line": "^TILE (\\w+)", "total": 9}]}

    def lease(self, **over):
        rec = {"owner": "local", "pid": os.getpid(), "purpose": "map bake", "workspaces": [str(self.root / "work")],
               "acquiredUtc": datetime.fromtimestamp(time.time() - 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **over}
        (self.root / "heavy.json").write_text(json.dumps(rec), encoding="utf-8")

    def test_the_running_job_reports_its_stages_and_processor_use(self):
        self.lease()
        rep = reporter.Reporter(self.cfg)
        first = rep.collect()["lease"]["work"]
        self.assertEqual([(s["name"], s["done"], s["total"], s["state"]) for s in first["stages"]], [("Bake tiles", 2, 9, "running")])
        self.assertNotIn("private", json.dumps(first))
        self.assertNotIn("Bake-1", json.dumps(first))
        with self.log.open("a", encoding="utf-8") as f:
            f.write("TILE three\n")
        time.sleep(0.05)
        second = rep.collect()["lease"]["work"]                # the same watcher: it goes on where it stopped reading
        self.assertEqual(second["stages"][0]["done"], 3)
        if os.name == "nt":
            self.assertGreaterEqual(second["cpu_cores"], 0)

    def test_a_hold_with_odd_or_dead_facts_still_reports(self):
        for over in ({"acquiredUtc": "not a time"}, {"acquiredUtc": 7}, {"workspaces": 3}):
            self.lease(**over)
            self.assertEqual(reporter.Reporter(self.cfg).collect()["lease"]["purpose"], "map bake", over)
        done = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
        self.lease(pid=int(done.stdout))
        self.assertNotIn("work", reporter.Reporter(self.cfg).collect()["lease"])

    def test_the_named_files_are_all_a_machine_needs(self):
        here = Path(reporter.__file__).resolve().parent
        self.assertLessEqual({"jobwatch.py", "sysinfo.py", "machine_queue.py"}, set(reporter.PARTS))
        self.assertTrue(all(size for _, _, size in reporter.code_stamp()))     # a change of any of them is seen
        guide = (here.parent / "docs" / "MACHINES.md").read_text(encoding="utf-8")
        for name in reporter.PARTS:
            shutil.copy(here / name, self.root)
            self.assertIn(f"`{name}`", guide)
        out = subprocess.run([sys.executable, str(self.root / "reporter.py"), "--help"], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)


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
        (self.root / ".fletchery").mkdir()
        (self.root / ".fletchery" / "progress.json").write_text('{"outputs": {"Logs/Specs.log": "Automation specs"}}', encoding="utf-8")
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
                   f"[{t_build}] PEAK  Build HarborEditor Development: step working set 8718 MB, step commit 6485 MB (its own processes); system commit peak 74846 MB (whole machine)\n"
                   f"[{t_val}] PEAK  ValidateData: step working set 11973 MB, step commit 15882 MB (its own processes); system commit peak 88157 MB (whole machine)\n")
        ue = lambda delta: datetime.fromtimestamp(self.now + delta, timezone.utc).strftime("%Y.%m.%d-%H.%M.%S:000")
        specs_text = (
            f"[{ue(-600)}][ 15]LogAutomationCommandLine: Display: Found 3223 automation tests based on 'Harbor'\n"
            f"[{ue(-580)}][ 20]LogAutomationController: Display: Test Started. Name={{FastSpec}} Path={{Harbor.FastSpec}}\n"
            f"[{ue(-579)}][ 21]LogAutomationController: Display: Test Completed. Result={{Success}} Name={{FastSpec}} Path={{Harbor.FastSpec}}\n"
            f"[{ue(-550)}][ 42]LogAutomationController: Display: Test Started. Name={{TerrainStrokePreview}} Path={{Harbor.Perf.TerrainStrokePreview}}\n"
            f"[{ue(-548)}][ 42]LogAutomationController: Error: Test Completed. Result={{Fail}} Name={{TerrainStrokePreview}} Path={{Harbor.Perf.TerrainStrokePreview}}\n"
            f"[{ue(-548)}][ 42]LogAutomationController: Error: height commit rebuilds collision [E:\\scratch-area\\Source\\HarborTests\\Private\\TerrainStrokePreviewSpec.cpp(57)]\n"
            f"[{ue(-420)}][947]LogAutomationController: Display: Test Started. Name={{LotLayout}} Path={{Harbor.Town.LotLayout}}\n"
            f"[{ue(-5)}][947]LogAudioMixer: Display: Audio Buffer Underrun (starvation) detected. InstanceID=1\n"
        )
        self.write("Logs/Specs.log", self.now - 5, specs_text)
        pipe = reporter.pipeline_progress(self.lease, self.now)
        self.assertIsNotNone(pipe)
        self.assertEqual([p["name"] for p in pipe["phases"]], ["Build HarborEditor Development", "ValidateData"])
        self.assertEqual(pipe["phases"][1]["sys_gb"], 86.1)
        sp = pipe["specs"]
        self.assertEqual((sp["total"], sp["passed"], sp["failed"]), (3223, 1, 1))
        self.assertEqual(sp["current"], "LotLayout")
        self.assertGreaterEqual(sp["stalled_s"], 400)
        self.assertEqual(sp["failures"][0]["name"], "TerrainStrokePreview")
        self.assertIn("Source\\HarborTests\\Private\\TerrainStrokePreviewSpec.cpp(57)", sp["failures"][0]["error"])
        self.assertIsNotNone(reporter._PR_RUN.search(self.lease["purpose"]))


if __name__ == "__main__":
    unittest.main()

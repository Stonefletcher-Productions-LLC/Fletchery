"""Machine collection: frames, build output, drives and the receipt. Temporary folders only; process lists are made up."""
from collections import namedtuple
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import buildtrim
import collector
import diskwatch
import frames
import scratch

try:
    import PIL  # noqa: F401
except ImportError:
    PIL = None

HOUR = 3600
Space = namedtuple("Space", "total used free")


def bmp(width=16, height=8, seed=0, bits=24, down=False, fourth=0):
    stride = (width * bits // 8 + 3) & ~3
    rows = []
    for y in range(height):
        row = b"".join(bytes(((x * 7 + seed) % 256, (y * 11) % 256, (x * y + seed) % 256)) + (bytes([fourth]) if bits == 32 else b"")
                       for x in range(width))
        rows.append(row.ljust(stride, b"\0"))
    body = b"".join(rows)
    head = struct.pack("<IiiHHIIiiII", 40, width, -height if down else height, 1, bits, 0, len(body), 0, 0, 0, 0)
    return b"BM" + struct.pack("<IHHI", 54 + len(body), 0, 0, 54) + head + body


def junction(link, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fletchery-collector-")).resolve()
        self.addCleanup(self.remove)
        self.now = time.time() + 30 * 86400     # everything made here is 30 days idle
        self.root = self.tmp / "captures"
        self.root.mkdir()

    def remove(self):
        # Junctions first, as links: never into where they lead.
        stack = [self.tmp]
        while stack:
            folder = stack.pop()
            for name, (_, _, is_folder, link) in frames.listing(folder).items():
                if link:
                    os.unlink(frames.long(folder / name)) if os.name != "nt" else os.rmdir(frames.long(folder / name))
                elif is_folder:
                    stack.append(folder / name)
        scratch._remove_tree(self.tmp)

    def film(self, name, count=62, kind="png", first=0, root=None):
        folder = (root or self.root) / name
        os.makedirs(frames.long(folder), exist_ok=True)
        for i in range(first, first + count):
            with open(frames.long(folder / f"frame-{i:05}.{kind}"), "wb") as handle:
                handle.write(bmp(seed=i) if kind == "bmp" else b"png" * 10)
        (folder / "run.log").write_text("log") if len(str(folder)) < 200 else None
        return folder

    def names(self, folder):
        return sorted(n for n in frames.listing(folder) if frames.FRAME.fullmatch(n))

    def go(self, act=True, lines=(), now=None, tight=False, view=None, **rule):
        rule = {"root": str(self.root), **rule}
        return frames.collect(rule, list(lines), now or self.now, act, low=tight, state=self.tmp / "state",
                              view=view or (lambda: list(lines)))

    def status(self, result, folder, step):
        return next(f[step] for f in result["folders"] if f["path"] == str(folder))


class FrameTest(Base):
    def test_report_changes_nothing_and_off_plans_nothing(self):
        folder = self.film("a", kind="bmp" if PIL else "png")
        before = frames.listing(folder)
        result = self.go(thin="report", convert="report" if PIL else "off")
        self.assertEqual(frames.listing(folder), before)
        self.assertEqual(result["freed_bytes"], 0)
        self.assertGreater(result["thin"]["groups"]["ready"]["saves"], 0)
        self.assertFalse((self.tmp / "state").exists())
        self.go(act=False, thin="on")       # a preview of a rule that is on
        self.assertEqual(frames.listing(folder), before)

    def test_thinning_keeps_ends_and_every_twelfth_and_is_then_done(self):
        folder = self.film("a", first=5)
        result = self.go(thin="on")
        self.assertEqual(self.names(folder), [f"frame-{i:05}.png" for i in (5, 12, 24, 36, 48, 60, 66)])
        self.assertTrue((folder / "run.log").exists())
        self.assertEqual(result["freed_bytes"], 55 * 30)
        self.assertEqual(result["thin"]["errors"], [])
        again = self.go(thin="on", now=self.now + 60 * 86400)
        self.assertEqual(self.status(again, folder, "thin"), "done")
        self.assertEqual(again["freed_bytes"], 0)

    def test_a_film_thinned_by_someone_else_is_done(self):
        for name, kept in (("index", [1, 13, 25, 37, 49, 61, 66]), ("number", [1, 12, 24, 36, 48, 60, 66])):
            folder = self.film(name, count=66, first=1)
            for i in set(range(1, 67)) - set(kept):
                (folder / f"frame-{i:05}.png").unlink()
            self.assertEqual(self.status(self.go(thin="on"), folder, "thin"), "done")

    def test_missing_frames_too_few_and_too_young_are_kept(self):
        gap, short, young = self.film("gap"), self.film("short", 20), self.film("young")
        (gap / "frame-00030.png").unlink()
        os.utime(young / "run.log", (self.now - 100 * HOUR,) * 2)      # another file in the folder counts as use
        result = self.go(thin="on")
        self.assertTrue(self.status(result, gap, "thin").startswith("unusual"))
        self.assertTrue(self.status(result, short, "thin").startswith("short"))
        self.assertTrue(self.status(result, young, "thin").startswith("young"))
        self.assertEqual(result["freed_bytes"], 0)

    def test_keep_protects_everything_below_and_from_above(self):
        folder = self.film("lane/battle/deep", kind="bmp")
        (self.root / "lane" / ".keep").touch()
        result = self.go(thin="on", convert="on")
        self.assertEqual(self.status(result, folder, "thin"), "held: .keep")
        self.assertEqual(self.status(result, folder, "convert"), "held: .keep")
        (self.root / "lane" / ".keep").unlink()
        (self.tmp / ".keep").touch()
        self.assertEqual(self.go(thin="on", convert="on")["freed_bytes"], 0)
        self.assertEqual(len(self.names(folder)), 62)

    def test_only_hold_and_skip(self):
        out, held, other, skipped = (self.film(n) for n in ("batch/one/b1", "batch/keep", "else", "slot/x"))
        result = self.go(thin="on", only=["batch/one", "batch/keep"], hold={"batch/keep": "still in review"}, skip=["slot"])
        self.assertEqual(self.status(result, held, "thin"), "held: still in review")
        self.assertEqual(self.status(result, other, "thin"), "held: not released in the profile")
        self.assertNotIn(str(skipped), [f["path"] for f in result["folders"]])
        self.assertEqual([len(self.names(f)) for f in (out, held, other, skipped)], [7, 62, 62, 62])

    def test_checkouts_and_junctions_are_never_entered(self):
        outside = self.film("film", root=self.tmp / "elsewhere")
        junction(self.root / "link", self.tmp / "elsewhere")
        checkout = self.film("checkout")
        (checkout / ".git").touch()
        self.assertEqual(self.go(thin="on")["freed_bytes"], 0)
        self.assertEqual(len(self.names(outside)), 62)
        with self.assertRaises(ValueError):
            self.go(thin="on", root=str(self.root / "link"))
        with self.assertRaises(ValueError):
            self.go(thin="on", root=str(self.root / "link" / "film"))

    def test_named_folders_lanes_and_whole_root_are_busy(self):
        folder = self.film("lane/battle-1")
        for name in (folder, self.root / "lane" / "tools" / "film.py", self.root):
            line = f'python "{str(name).replace(chr(92), "/").lower()}"'
            self.assertTrue(self.status(self.go(thin="on", lines=[line]), folder, "thin").startswith("busy"), line)
        # It came into use after the plan was made.
        late = [f"python {folder.as_posix().lower()}"]
        result = self.go(thin="on", view=lambda: late)
        self.assertEqual((len(self.names(folder)), len(result["thin"]["errors"])), (62, 1))

    def test_a_deeper_lane_frees_the_other_takes_only(self):
        one, two = self.film("captures/c25/one/a"), self.film("captures/c25/two/a")
        c25 = self.root / "captures" / "c25"
        for name, busy in ((one, (1, 0)), (c25 / "one" / "x.py", (1, 0)), (c25 / "tools" / "x.py", (0, 0)), (c25, (1, 1)),
                           (c25.parent, (1, 1)), (self.root, (1, 1)), (c25 / "one-more", (0, 0))):
            line = f'python "{str(name).replace(chr(92), "/").lower()}"'
            result = self.go(act=False, thin="on", laneDepth=3, lines=[line])
            self.assertEqual(tuple(int(self.status(result, f, "thin").startswith("busy")) for f in (one, two)), busy, line)
        with self.assertRaises(ValueError):
            self.go(thin="on", laneDepth=0)

    def test_hidden_programs_change_nothing_but_are_still_reported(self):
        folder = self.film("a")
        result = frames.collect({"root": str(self.root), "thin": "on"}, [], self.now, True, blind="cannot see git.exe")
        self.assertEqual(len(self.names(folder)), 62)
        self.assertEqual(result["thin"]["waiting"], "cannot see git.exe")
        self.assertEqual(result["thin"]["groups"]["ready"]["folders"], 1)

        def hidden():
            raise scratch.Blind("hidden", [], ["git.exe"])
        self.assertEqual(self.go(thin="on", view=hidden)["thin"]["stopped"], "hidden")
        self.assertEqual(len(self.names(folder)), 62)

    def test_a_file_that_appears_stops_thinning_and_it_is_taken_up_again(self):
        folder, real, seen = self.film("a", 122), os.unlink, []

        def unlink(path, *a, **k):
            seen.append(path)
            if len(seen) == 10:
                (folder / "new.txt").touch()
                os.utime(folder / "new.txt", (1, 1))
            return real(path, *a, **k)
        with patch.object(frames.os, "unlink", unlink):
            result = self.go(thin="on")
        self.assertIn("appeared", result["thin"]["errors"][0])
        self.assertTrue((folder / "new.txt").exists())
        left = len(self.names(folder))
        self.assertTrue(11 < left < 122)
        self.assertEqual(self.go(thin="on")["thin"]["errors"], [])
        self.assertEqual(self.names(folder), [f"frame-{i:05}.png" for i in [*range(0, 121, 12), 121]])

    @unittest.skipUnless(os.name == "nt", "Windows locks")
    def test_a_locked_frame_stops_the_folder_only(self):
        locked, free = self.film("a"), self.film("b")
        with open(locked / "frame-00003.png", "rb"):
            result = self.go(thin="on")
        self.assertEqual(len(result["thin"]["errors"]), 1)
        self.assertTrue((locked / "frame-00003.png").exists())
        self.assertEqual(len(self.names(free)), 7)

    def test_bad_settings_are_refused(self):
        for bad in ({"thin": "yes"}, {"thining": "on"}, {"thinIdleHours": 1}, {"low": {"thinIdleHours": 500}},
                    {"low": {"thinIdleHours": 2}}, {"only": "a"}, {"hold": ["a"]}):
            with self.assertRaises(ValueError, msg=str(bad)):
                self.go(**bad)
        for root in ("captures", self.tmp.anchor, str(self.tmp / "missing")):
            with self.assertRaises(ValueError):
                self.go(root=root)

    def test_low_space_uses_the_stated_shorter_time(self):
        folder = self.film("a")
        rule = dict(thin="on", thinIdleHours=2000, low={"thinIdleHours": 48})
        self.assertEqual(self.go(**rule)["freed_bytes"], 0)
        self.assertGreater(self.go(tight=True, **rule)["freed_bytes"], 0)
        self.assertEqual(len(self.names(folder)), 7)

    def test_a_scan_that_runs_out_of_time_changes_nothing(self):
        folder = self.film("a")
        result = frames.collect({"root": str(self.root), "thin": "on"}, [], self.now, True, deadline=time.monotonic() - 1)
        self.assertFalse(result["scanned"])
        self.assertIn("time limit", result["thin"]["waiting"])
        self.assertEqual(len(self.names(folder)), 62)


@unittest.skipUnless(PIL and importlib.util.find_spec("imageio_ffmpeg"), "Pillow and imageio-ffmpeg")
class FilmTest(Base):
    def pictures(self, name="a", count=62, first=3):
        from PIL import Image, ImageDraw
        folder = self.root / name
        folder.mkdir(parents=True)
        for i in range(first, first + count):
            image = Image.new("RGB", (160, 90), (40, 80, 120))
            ImageDraw.Draw(image).rectangle((i, 20, i + 30, 60), fill=(200, 160, 60))
            image.save(folder / f"frame-{i:05}.png")
        return folder

    def test_every_frame_is_in_the_film_before_any_goes(self):
        folder = self.pictures()
        result = self.go(thin="on", film="on")
        self.assertEqual(result["thin"]["errors"], [])
        self.assertTrue((folder / frames.FILM).is_file())
        self.assertIn("frame=   62", frames.ffmpeg(["-i", str(folder / frames.FILM), "-f", "null", "-"], 30).replace("frame= 62", "frame=   62"))
        self.assertEqual(frames.shape([int(n[6:11]) for n in self.names(folder)]), "thinned")
        self.assertEqual(self.status(self.go(thin="on", film="on"), folder, "thin"), "done")

    def test_no_film_no_thinning(self):
        folder = self.pictures()
        before = self.names(folder)
        with patch.object(frames, "ffmpeg", side_effect=RuntimeError("broken")):
            result = self.go(thin="on", film="on")
        self.assertIn("broken", result["thin"]["errors"][0])
        self.assertEqual(self.names(folder), before)

    def test_a_film_of_something_else_stops_it(self):
        folder, other = self.pictures("a"), self.pictures("b", 70, 40)
        self.go(thin="on", film="on", only=["b"])
        (folder / frames.FILM).write_bytes((other / frames.FILM).read_bytes())
        os.utime(folder / frames.FILM, (1, 1))
        before = self.names(folder)
        result = self.go(thin="on", film="on", only=["a"])
        self.assertIn("does not match", result["thin"]["errors"][0])
        self.assertEqual(self.names(folder), before)

    def test_a_slow_film_does_not_hold_up_the_others(self):
        slow, quick = self.pictures("slow", 63), self.pictures("quick", 64)
        real, before = frames.film_run, self.names(slow)

        def film(run, deadline):
            if run["path"] == slow:
                raise subprocess.TimeoutExpired("ffmpeg", 1)
            real(run, deadline)
        with patch.object(frames, "film_run", side_effect=film) as made:
            result = self.go(thin="on", film="on")
        self.assertEqual([call.args[0]["path"] for call in made.call_args_list], [slow, quick])     # the shorter one first
        self.assertEqual((self.names(slow), result["thin"]["stopped"]), (before, ""))
        self.assertIn("took over 10 minutes", result["thin"]["errors"][0])
        self.assertLess(len(self.names(quick)), 10)

    def test_unreadable_pictures_are_left(self):
        folder = self.film("a")      # not real PNG data
        before = self.names(folder)
        self.assertTrue(self.go(thin="on", film="on")["thin"]["errors"])
        self.assertEqual(self.names(folder), before)


class PlacesTest(Base):
    def test_limits_and_misplaced_folders_are_named(self):
        import collector
        for name in ("Dev/One", "Dev/Two", "Surprise"):
            (self.tmp / name).mkdir(parents=True)
        (self.tmp / "Dev" / "One" / "big.bin").write_bytes(b"x" * 5000)
        os.makedirs(self.tmp / "state")
        drive = self.tmp.as_posix()
        config = {drive: {"expected": ["dev", "captures", "state"], "folders": [
            {"path": drive + "/Dev/*", "limitGB": 3000 / 2 ** 30}, {"path": drive + "/Dev/Two", "owner": "me"}]}}
        rows = diskwatch.known_folders(config, self.tmp / "state", self.now, time.monotonic() + 30)
        self.assertEqual({(Path(r["path"]).name, r["owner"]) for r in rows}, {("One", "One"), ("Two", "me")})
        said = collector.needs_person({"projects": {}, "drives": {}, "folders": rows, "strays": diskwatch.strays(config)})
        self.assertEqual(len(said), 2, said)
        self.assertIn("/Dev/One (One) holds", said[0])
        self.assertIn("Surprise is not one of the agreed folders", said[1])


@unittest.skipUnless(PIL, "Pillow")
class ConvertTest(Base):
    def test_every_pixel_survives_and_other_files_stay(self):
        from PIL import Image
        folder = self.film("a", 20, "bmp")
        (folder / "other.bmp").write_bytes(bmp())
        want = {}
        for i in range(20):
            with Image.open(folder / f"frame-{i:05}.bmp") as image:
                want[i] = image.convert("RGB").tobytes()
        stamp = (folder / "frame-00004.bmp").stat().st_mtime_ns
        result = self.go(convert="on")
        self.assertEqual(result["convert"]["errors"], [])
        self.assertEqual(result["convert"]["files"], 20)
        self.assertEqual(self.names(folder), [f"frame-{i:05}.png" for i in range(20)])
        for i in range(20):
            with Image.open(folder / f"frame-{i:05}.png") as image:
                self.assertEqual(image.tobytes(), want[i])
        self.assertEqual((folder / "frame-00004.png").stat().st_mtime_ns, stamp)
        self.assertTrue((folder / "other.bmp").exists() and (folder / "run.log").exists())
        self.assertIn("BMP frames left: 0", (folder / frames.MARKER).read_text())
        self.assertEqual(self.status(self.go(convert="on"), folder, "convert"), "done")

    def test_plain_bmp_forms_and_refused_ones(self):
        one = frames.bmp_pixels(bmp(5, 3))
        self.assertEqual(one[:2], (5, 3))
        flipped = frames.bmp_pixels(bmp(5, 3, down=True))
        self.assertEqual(b"".join(flipped[2][i:i + 15] for i in (30, 15, 0)), one[2])
        self.assertEqual(frames.bmp_pixels(bmp(5, 3, bits=32, fourth=255)), one)
        self.assertTrue(frames.same_pixels(frames.encode(*one), *one))
        self.assertFalse(frames.same_pixels(frames.encode(5, 3, bytes(45)), *one))
        mixed = bytearray(bmp(5, 3, bits=32))
        mixed[57] = 9
        for bad in (bytes(mixed), bmp() + b"x", bmp()[:-1], b"BM", bmp(bits=24)[:28] + b"\x08\0" + bmp()[30:]):
            with self.assertRaises(ValueError):
                frames.bmp_pixels(bad)

    def test_failed_conversions_leave_the_bmp_and_nothing_else(self):
        folder = self.film("a", 5, "bmp")
        before = frames.listing(folder)
        with patch.object(frames, "same_pixels", return_value=False):
            result = self.go(convert="on")
        self.assertIn("did not match", result["convert"]["errors"][0])
        self.assertEqual(frames.listing(folder), before)
        with patch.object(frames, "encode", side_effect=OSError("disk full")):
            self.assertIn("disk full", str(self.go(convert="on")["convert"]["errors"]))
        self.assertEqual(frames.listing(folder), before)
        with patch.dict("sys.modules", {"PIL": None}):
            self.assertIn("Pillow", self.go(convert="on")["convert"]["errors"][0])
        self.assertEqual(frames.listing(folder), before)

    @unittest.skipUnless(os.name == "nt", "Windows locks")
    def test_an_open_bmp_keeps_its_bmp_and_drops_the_new_png(self):
        folder = self.film("a", 5, "bmp")
        with open(folder / "frame-00002.bmp", "rb"):
            result = self.go(convert="on")
        self.assertEqual(len(result["convert"]["errors"]), 1)
        self.assertEqual(self.names(folder), ["frame-00000.png", "frame-00001.png", "frame-00002.bmp", "frame-00003.bmp", "frame-00004.bmp"])
        self.assertEqual(self.go(convert="on")["convert"]["files"], 3)      # the next pass finishes it

    def test_cut_off_between_the_last_two_steps_and_half_written(self):
        folder = self.film("a", 4, "bmp")
        (folder / "frame-00001.png").write_bytes(frames.encode(*frames.bmp_pixels((folder / "frame-00001.bmp").read_bytes())))
        (folder / ("frame-00002.png" + frames.TEMP)).write_bytes(b"half")
        self.assertEqual(self.go(convert="on")["convert"]["errors"], [])
        self.assertEqual(self.names(folder), [f"frame-{i:05}.png" for i in range(4)])
        self.assertEqual(len(frames.listing(folder)), 6)
        other = self.film("b", 4, "bmp")
        (other / "frame-00001.png").write_bytes(frames.encode(16, 8, bytes(16 * 8 * 3)))
        self.assertIn("different", self.go(convert="on")["convert"]["errors"][0])
        self.assertTrue((other / "frame-00001.bmp").exists())

    def test_a_new_file_or_changed_frame_mid_run_stops_the_folder(self):
        folder, real, calls = self.film("a", 6, "bmp"), frames.encode, []

        def encode(*a):
            calls.append(1)
            if len(calls) == 4:     # the first call only measures the saving
                (folder / "frame-00006.bmp").write_bytes(bmp(seed=6))
            return real(*a)
        with patch.object(frames, "encode", encode):
            result = self.go(convert="on")
        self.assertIn("appeared", result["convert"]["errors"][0])
        self.assertTrue((folder / "frame-00006.bmp").exists())
        self.assertEqual(result["convert"]["files"], 3)

    def test_time_limit_then_the_next_run_goes_on_and_thinning_waits(self):
        folder = self.film("a", 62, "bmp")
        result = self.go(convert="on", thin="on", convertMinutes=0)
        self.assertIn("time limit", result["convert"]["stopped"])
        self.assertTrue(self.status(result, folder, "thin").startswith("later"))
        real, calls = frames.convert_frame, []

        def slow(*a):
            calls.append(1)
            return real(*a)
        with patch.object(frames, "convert_frame", slow), \
                patch.object(frames, "game_state", side_effect=lambda *a: "a game is running" if len(calls) >= 10 else ""):
            self.assertEqual(self.go(convert="on", thin="on")["convert"]["stopped"], "a game is running")
        self.assertEqual(sum(n.endswith(".png") for n in self.names(folder)), 10)
        self.assertEqual(self.go(convert="on", thin="on")["convert"]["files"], 52)
        self.assertEqual(self.go(convert="on", thin="on")["thin"]["files"], 55)
        self.assertEqual(len(self.names(folder)), 7)

    def test_queue_and_game_hold_make_it_wait(self):
        folder = self.film("lane/a", 4, "bmp")
        queue = self.tmp / "slot"
        for part in ("tickets", "waiting", "jobs/j1"):
            (queue / part).mkdir(parents=True)
        log = queue / "hold.log"
        rule = dict(convert="on", queue=str(queue), gameHold={"log": str(log), "process": "Hold.ps1"})
        watching = ["powershell -file x:/slot/hold.ps1"]

        def waits(lines=watching):
            return self.go(lines=lines, **rule)["convert"]["waiting"]
        self.assertIn("cannot be read", waits())
        log.write_text("2026-01-01T00:00:00 started, pid 1\n2026-01-01T01:00:00 holding: Game is running\n")
        self.assertIn("Game", waits())
        log.write_text("2026-01-01T00:00:00 holding: Game is running\n2026-01-01T01:00:00 released: no game running\n")
        self.assertIn("unknown", waits([]))
        (queue / "tickets" / "1.running").touch()
        self.assertIn("capture job", waits())
        (queue / "tickets" / "1.running").unlink()
        (queue / "waiting" / "j1.job").touch()
        self.assertIn("queue cannot be read", waits())
        (queue / "jobs" / "j1" / "run.ps1").write_text(f"& '{self.root}\\lane\\go.ps1'")
        self.assertTrue(self.status(self.go(lines=watching, **rule), folder, "convert").startswith("busy"))
        self.assertEqual(len([n for n in self.names(folder) if n.endswith("bmp")]), 4)
        (queue / "waiting" / "j1.job").unlink()
        self.assertEqual(self.go(lines=watching, **rule)["convert"]["files"], 4)

    def test_long_paths(self):
        folder = self.film("/".join(["a-long-folder-name-for-a-capture-run"] * 8), 62, "bmp")
        self.assertGreater(len(str(folder)), 260)
        self.assertEqual(self.go(convert="on")["convert"]["files"], 62)
        self.assertEqual(self.go(thin="on")["thin"]["files"], 55)
        self.assertEqual(len(self.names(folder)), 7)


class BuildTest(Base):
    def setUp(self):
        super().setUp()
        self.builds = self.tmp / "builds"
        self.source = self.tmp / "source"
        for name in ("One", "Two"):
            for part in ("Binaries/Win64", "Intermediate/Build"):
                (self.builds / name / part).mkdir(parents=True)
                (self.builds / name / part / "x.bin").write_bytes(b"x" * 1000)
            (self.builds / name / "notes.txt").write_text("only copy")
            (self.source / name / "ue").mkdir(parents=True)
            for part in ("Binaries", "Intermediate"):
                junction(self.source / name / "ue" / part, self.builds / name / part)

    def clear(self, act=True, lines=(), view=None, now=None, blind="", **rule):
        rule = {"root": str(self.builds), "mode": "on", "release": {"One": ["Binaries", "Intermediate"]},
                "linkedFrom": [str(self.source)], **rule}
        return buildtrim.collect(rule, list(lines), now or self.now, act, blind=blind, view=view or (lambda: list(lines)))

    def state(self, result, name):
        return next(r["status"] for r in result["folders"] if Path(r["path"]).name == name)

    def test_only_released_contents_go_and_junctions_still_resolve(self):
        self.assertEqual(self.clear(act=False)["would_free_bytes"], 2000)
        self.assertEqual(self.clear(mode="report")["freed_bytes"], 0)
        self.assertTrue((self.builds / "One/Binaries/Win64/x.bin").exists())
        result = self.clear()
        self.assertEqual((result["freed_bytes"], result["errors"]), (2000, []))
        self.assertEqual(os.listdir(self.source / "One" / "ue" / "Binaries"), [])
        self.assertTrue((self.builds / "One" / "notes.txt").exists())
        self.assertEqual(self.state(result, "Two"), "held: not released in the profile")
        self.assertTrue((self.builds / "Two/Binaries/Win64/x.bin").exists())
        self.assertEqual(self.state(self.clear(), "One"), "done")

    def test_in_use_directly_or_through_the_junction(self):
        for name in (self.builds / "One", self.source / "One" / "ue" / "Game.uproject", self.source / "One" / "tools"):
            result = self.clear(lines=[f'editor "{name.as_posix().lower()}"'])
            self.assertTrue(self.state(result, "One").startswith("busy"), name)
        late = self.clear(view=lambda: [f"editor {(self.source / 'One').as_posix().lower()}/x"])
        self.assertEqual((late["freed_bytes"], len(late["errors"])), (0, 1))
        self.assertIn("cannot be read", self.clear(linkedFrom=[str(self.tmp / "missing")])["waiting"])
        self.assertEqual(self.clear(blind="hidden")["freed_bytes"], 0)
        self.assertTrue((self.builds / "One/Binaries/Win64/x.bin").exists())

    def test_keep_hold_young_links_and_checkouts(self):
        self.assertTrue(self.state(self.clear(now=time.time()), "One").startswith("young"))
        self.assertEqual(self.state(self.clear(hold={"One": "in use"}), "One"), "held: in use")
        (self.builds / "One" / ".keep").touch()
        self.assertEqual(self.state(self.clear(), "One"), "held: .keep")
        (self.builds / "One" / ".keep").unlink()
        junction(self.builds / "One" / "Binaries" / "out", self.builds / "Two")
        self.assertTrue(self.state(self.clear(), "One").startswith("error"))
        self.assertTrue((self.builds / "Two/Binaries/Win64/x.bin").exists())
        os.rmdir(self.builds / "One" / "Binaries" / "out") if os.name == "nt" else os.unlink(self.builds / "One" / "Binaries" / "out")
        (self.builds / "One" / ".git").touch()
        self.assertEqual(self.state(self.clear(), "One"), "held: a checkout")

    @unittest.skipUnless(os.name == "nt", "Windows locks")
    def test_a_locked_file_is_an_error_not_a_success(self):
        with open(self.builds / "One/Binaries/Win64/x.bin", "rb"):
            result = self.clear()
        self.assertEqual(len(result["errors"]), 1)
        self.assertTrue((self.builds / "One/Binaries/Win64/x.bin").exists())

    def test_a_file_that_appears_is_kept(self):
        real = os.unlink

        def unlink(path, *a, **k):
            (self.builds / "One/Binaries/Win64/new.bin").write_bytes(b"new")
            return real(path, *a, **k)
        with patch.object(buildtrim.os, "unlink", unlink):
            result = self.clear()
        self.assertTrue((self.builds / "One/Binaries/Win64/new.bin").exists())
        self.assertEqual(len(result["errors"]), 1)

    def test_bad_names_are_refused(self):
        for bad in ({"release": {"..": ["x"]}}, {"release": {"One": ["../Two"]}}, {"release": {"One": [""]}},
                    {"release": {"One": ["C:/x"]}}, {"mode": "remove"}, {"idleHours": 1}, {"realease": {}}):
            with self.assertRaises(ValueError, msg=str(bad)):
                self.clear(**bad)


class ProcessListTest(unittest.TestCase):
    def test_only_a_whole_list_is_used_and_a_passing_program_is_waited_out(self):
        blind = scratch.Blind("hidden", ["seen"], ["bash.exe"])
        with patch.object(scratch, "LOOK_PAUSE", 0):
            with patch.object(scratch, "_ask_command_lines", side_effect=[blind, ["whole"]]):
                self.assertEqual(scratch.command_lines(), ["whole"])
            with patch.object(scratch, "_ask_command_lines", side_effect=[blind] * 9) as ask:
                with self.assertRaises(scratch.Blind):
                    scratch.command_lines()
                self.assertEqual(ask.call_count, scratch.LOOKS)
            with patch.object(scratch, "_ask_command_lines", side_effect=RuntimeError("Cannot list")) as ask:
                with self.assertRaisesRegex(RuntimeError, "Cannot list"):
                    scratch.command_lines()
                self.assertEqual(ask.call_count, 2)     # one more try, not more
            with patch.object(scratch, "_ask_command_lines", side_effect=[RuntimeError("Cannot list"), ["whole"]]):
                self.assertEqual(scratch.command_lines(), ["whole"])

    @unittest.skipUnless(os.name == "nt", "Windows processes")
    def test_windows_shows_real_programs_and_what_they_run_under(self):
        named = "X:/Some  Folder/film"      # two spaces: a name must come through exactly as it is
        child = subprocess.Popen([sys.executable, "-c", "input()", named], stdin=subprocess.PIPE)
        try:
            started = time.monotonic()
            rows = {row[0]: row for row in scratch._windows_processes()}
            self.assertLess(time.monotonic() - started, 30)
            self.assertIn(named, rows[child.pid][2])
            self.assertEqual(rows[child.pid][3][0].lower(), rows[os.getpid()][1].lower())
            self.assertTrue(rows[os.getpid()][2])
        finally:
            child.communicate(b"\n")
        self.assertNotIn(child.pid, [row[0] for row in scratch._windows_processes()])
        with patch.object(scratch, "_windows_processes", side_effect=OSError("no answer")):
            with self.assertRaisesRegex(RuntimeError, "Cannot list running processes: no answer"):
                scratch._ask_command_lines()

    def test_a_parent_younger_than_its_child_is_not_its_parent(self):
        found = {1: ("services.exe", 0, 10), 2: ("agent.exe", 1, 20), 3: ("shell.exe", 2, 30), 4: ("tool.exe", 5, 30),
                 5: ("agent.exe", 1, 40), 6: ("loop.exe", 7, 5), 7: ("loop2.exe", 6, 5)}
        self.assertEqual(scratch._above(3, found), ("agent.exe", "services.exe"))
        self.assertEqual(scratch._above(4, found), ())
        self.assertEqual(scratch._above(6, found), ("loop2.exe",))


class UnreadableTest(Base):
    """A program that cannot be read holds everything, or exactly the folders its owner says it can use."""

    def setUp(self):
        super().setUp()
        self.agent = self.tmp / "agent"
        self.agent.mkdir()
        scratch._links_out.cache_clear()

    def lines(self, *uses, name="powershell.exe", parents=("agent.exe", "services.exe"), under="agent.exe"):
        rules = [{"program": "powershell.exe", "under": under, "uses": [str(u) for u in uses]}]
        return scratch.readable_lines([(1, "me", "me"), (2, name, "", parents)], 1, rules)

    def test_without_a_rule_that_fits_everything_is_held(self):
        for change in ({"parents": ()}, {"parents": ("other.exe",)}, {"name": "git.exe"}):
            with self.assertRaises(scratch.Blind, msg=str(change)):
                self.lines(self.agent, **change)
        with self.assertRaisesRegex(scratch.Blind, "powershell.exe under agent.exe"):
            scratch.readable_lines([(1, "me", "me"), (2, "powershell.exe", "", ("agent.exe",))], 1)
        with self.assertRaises(scratch.Blind):      # one program is covered, the other is not
            scratch.readable_lines([(1, "me", "me"), (2, "powershell.exe", "", ()), (3, "git.exe", "", ())], 1,
                                   [{"program": "powershell.exe", "uses": [str(self.agent)]}])

    def test_the_used_folder_what_is_in_it_and_what_holds_it_are_in_use(self):
        lines = self.lines(self.agent)
        for busy in (self.agent, self.agent / "work" / "deep", self.tmp):
            self.assertTrue(scratch.named_by(busy, lines), busy)
        for free in (self.root, self.tmp / "agent-2", self.tmp / "agen"):
            self.assertFalse(scratch.named_by(free, lines), free)
        self.assertTrue(scratch.named_by(self.tmp / "town", [scratch.Uses(self.tmp / "town-logs")]))   # its job's output

    def test_junctions_to_and_from_a_used_folder_do_not_hide_it(self):
        junction(self.tmp / "way-in", self.agent)
        self.assertTrue(scratch.named_by(self.tmp / "way-in" / "x", self.lines(self.agent)))
        self.assertTrue(scratch.named_by(self.agent / "x", self.lines(self.tmp / "way-in")))
        folder = self.film("a")
        (self.agent / "work").mkdir()
        self.assertFalse(scratch.named_by(folder, self.lines(self.agent)))
        junction(self.agent / "work" / "films", self.root)
        scratch._links_out.cache_clear()
        self.assertTrue(scratch.named_by(folder, self.lines(self.agent)))
        scratch._links_out.cache_clear()
        with patch.object(scratch.os, "scandir", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(RuntimeError, "Cannot see where the links"):
                self.lines(self.agent)

    def test_only_films_outside_the_used_folder_are_thinned(self):
        busy, free = self.film("lane/a"), self.film("other/a")
        lines = self.lines(self.root / "lane")
        result = self.go(thin="on", lines=lines)
        self.assertTrue(self.status(result, busy, "thin").startswith("busy"))
        self.assertEqual((len(self.names(busy)), len(self.names(free))), (62, 7))
        late = self.film("late")        # the program starts after the plan was made
        self.assertEqual(self.go(thin="on", view=lambda: self.lines(self.root))["freed_bytes"], 0)
        self.assertEqual(len(self.names(late)), 62)

    def test_vague_rules_are_refused(self):
        here = str(self.agent)
        for bad in ({"program": "*", "uses": [here]}, {"program": "power*", "uses": [here]}, {"uses": [here]},
                    {"program": "git.exe"}, {"program": "git.exe", "uses": []}, {"program": "git.exe", "uses": here},
                    {"program": "git.exe", "uses": ["agent"]}, {"program": "git.exe", "uses": [here + "-typo"]},
                    {"program": "git.exe", "uses": [here], "undr": "x"}, {"program": "git.exe", "under": "*", "uses": [here]}, "x"):
            with self.assertRaises(ValueError, msg=str(bad)):
                scratch.command_lines([bad])
        with self.assertRaises(ValueError):
            scratch.command_lines({"program": "git.exe"})
        scratch.check_unreadable([{"program": "*", "under": "agent.exe", "uses": [here], "note": "CI"}])


class RunTest(Base):
    def setUp(self):
        super().setUp()
        self.first, self.second = self.tmp / "one", self.tmp / "two"      # two mounted volumes
        self.free = {str(self.first): 500 * diskwatch.GB, str(self.second): 30 * diskwatch.GB}
        self.repo = self.tmp / "repo"
        for folder in (self.first / "wt", self.second, self.repo):
            folder.mkdir(parents=True)
        scratch._git(self.repo, "init", "-q")
        view = patch.object(scratch, "command_lines", return_value=[])
        view.start()
        self.addCleanup(view.stop)

    def pass_(self, apply=True, at=None, **changes):
        profile = self.tmp / "machine.json"
        drives = {self.first.as_posix(): {"lowGB": 100}, self.second.as_posix(): {
            "lowGB": 100, "floorGB": 40, "floorAction": "Pause the queue.",
            "folders": [{"path": str(self.second), "owner": "Films"}]}}
        config = {"drives": drives, "projects": {"Sample": {
            "repository": str(self.repo), "roots": [str(self.first / "wt")], "mode": "remove",
            "captures": [{"root": str(d), "thin": "on", "thinIdleHours": 1000, "low": {"thinIdleHours": 48}}
                         for d in (self.first, self.second)], **changes}}}
        profile.write_text(json.dumps(config))
        usage = lambda p: Space(1000 * diskwatch.GB, 0, self.free[str(Path(p))])      # noqa: E731
        with patch.object(collector.time, "time", return_value=at or self.now), \
                patch.object(diskwatch.drives, "__defaults__", (usage,)), patch.object(collector.sys, "stdout", None):
            code = collector.run(profile, apply)
        return code, json.loads((self.tmp / "collection" / ("latest.json" if apply else "preview.json")).read_text())

    def test_every_capture_root_gets_a_share_of_the_time(self):
        seen, real = [], frames.collect

        def look(*args, **more):
            seen.append(more["deadline"] - time.monotonic())
            return real(*args, **more)
        with patch.object(frames, "collect", side_effect=look):
            self.pass_(apply=False)
        self.assertEqual(len(seen), 2)
        self.assertAlmostEqual(seen[0], 15 * 60, delta=30)
        self.assertAlmostEqual(seen[1], 30 * 60, delta=30)

    def test_both_drives_and_low_space_is_strict_only_where_it_is_low(self):
        roomy, tight = self.film("a", root=self.first), self.film("a", root=self.second)
        code, report = self.pass_()
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual((len(self.names(roomy)), len(self.names(tight))), (62, 7))
        freed = report["freed_bytes"]["by_drive"]
        self.assertEqual((freed[self.first.as_posix()], freed[self.second.as_posix()]), (0, 55 * 30))
        words = "\n".join(report["summary"])
        self.assertIn(f"Freed on {self.first.as_posix()} 0.0 GB because:", words)
        self.assertIn("changed too recently", words)
        self.assertIn("below its floor of 40.0 GB. Pause the queue.", words)
        self.assertEqual(report["folders"][0]["owner"], "Films")
        self.assertTrue((self.tmp / "collection" / "summary.txt").read_text().startswith(self.first.as_posix()))

    def test_history_gives_the_change_and_days_until_full(self):
        self.pass_()
        self.free[str(self.second)] -= 10 * diskwatch.GB
        _, report = self.pass_(at=self.now + 86400)
        drive = report["drives"][self.second.as_posix()]
        self.assertEqual((drive["change_bytes"], drive["days_until_full"]), (-10 * diskwatch.GB, 2.0))
        self.assertIsNone(report["drives"][self.first.as_posix()]["days_until_full"])
        self.assertEqual(len(diskwatch.read_history(self.tmp / "collection")), 2)

    def test_a_preview_changes_nothing_and_leaves_the_real_receipt(self):
        folder = self.film("a", root=self.second)
        _, report = self.pass_(apply=False)
        self.assertEqual(len(self.names(folder)), 62)
        self.assertIn("This was a preview. Nothing was changed.", report["summary"])
        self.assertEqual(sorted(os.listdir(self.tmp / "collection")), ["folders.json", "preview.json", "preview.txt"])

    def test_errors_and_an_unfinished_run_are_visible(self):
        (self.tmp / "collection").mkdir()
        (self.tmp / "collection" / "running.json").write_text("{}")
        code, report = self.pass_(captures=[{"root": str(self.tmp / "gone"), "thin": "on"}],
                                  builds=[{"root": str(self.second), "mode": "report", "typo": 1}])
        self.assertEqual(code, 1)
        text = "\n".join(report["errors"])
        for part in ("did not finish", "gone", "typo"):
            self.assertIn(part, text)
        self.assertFalse((self.tmp / "collection" / "running.json").exists())
        self.assertEqual(self.pass_(misspelt=1)[1]["projects"]["Sample"]["error"], "Unknown project setting: misspelt")

    def test_hidden_programs_wait_and_say_so(self):
        folder = self.film("a", root=self.second)
        with patch.object(scratch, "command_lines", side_effect=scratch.Blind("Cannot read git.exe", [], ["git.exe"])):
            _, report = self.pass_()
        self.assertEqual(len(self.names(folder)), 62)
        self.assertIn("Cannot read git.exe", "\n".join(report["summary"]))

    def test_no_process_list_changes_nothing_but_still_looks_and_is_an_error(self):
        folder = self.film("a", root=self.second)
        with patch.object(scratch, "command_lines", side_effect=RuntimeError("Cannot list running processes: no answer")):
            code, report = self.pass_()
        self.assertEqual((code, len(self.names(folder))), (1, 62))
        self.assertIn("Sample: Cannot list running processes: no answer", report["errors"])
        self.assertEqual(report["projects"]["Sample"]["frames"][1]["thin"]["groups"]["ready"]["folders"], 1)

    def test_a_described_unreadable_program_holds_only_its_folders(self):
        busy, free = self.film("agent/a", root=self.second), self.film("b", root=self.second)
        rows = [(os.getpid(), "me", "me"), (2, "git.exe", "", ("agent.exe",))]
        rules = [{"program": "git.exe", "under": "agent.exe", "uses": [str(self.second / "agent")]}]
        real, wanted = json.dumps, {}

        def look(unreadable=()):
            wanted["rules"] = unreadable
            return scratch.readable_lines(rows, os.getpid(), unreadable)
        with patch.object(scratch, "command_lines", side_effect=look), \
                patch.object(json, "dumps", lambda o, **k: real({**o, "unreadable": rules} if "projects" in o and "drives" in o
                                                                 and "schema" not in o else o, **k)):
            code, report = self.pass_()
        self.assertEqual((code, wanted["rules"]), (0, rules))
        self.assertEqual((len(self.names(busy)), len(self.names(free))), (62, 7))
        self.assertEqual(report["projects"]["Sample"]["unreadable"],
                         [{"program": "git.exe under agent.exe", "uses": [(self.second / "agent").as_posix().lower()]}])
        self.assertEqual(report["projects"]["Sample"]["waiting"], "")

    def test_maintenance_log_errors(self):
        (self.tmp / "2.log").write_text("fine\n  error: would be overwritten by checkout:\nerror text\n")
        self.assertEqual(collector.log_errors(self.tmp), ["2.log: error: would be overwritten by checkout:"])

    def test_drive_names(self):
        config = {"E:": {}, "F:": {}}
        self.assertEqual([diskwatch.drive_of(p, config) for p in ("E:\\a", "f:/b", "G:/c")], ["E:", "F:", ""])
        with self.assertRaises(ValueError):
            diskwatch.drives({"E": {}}, [], 0)


if __name__ == "__main__":
    unittest.main()

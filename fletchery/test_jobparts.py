"""The parts under the Work list: what is remembered (workhist.py), what a machine says of its job (jobwatch.py, sysinfo.py),
local job files (localjobs.py), the log download (runlog.py) and text cleaning (privacy.py). Made-up names only."""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import jobwatch  # noqa: E402
import localjobs  # noqa: E402
import privacy  # noqa: E402
import runlog  # noqa: E402
import sysinfo  # noqa: E402
import workhist  # noqa: E402

KEY = ("Tidewater-Games/Harbor", "check.yml", "Test", "Build", "unreal")


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(os.path.realpath(tmp.name))


class Remembered(Folder):
    def test_keeps_twelve_counts_once_and_needs_three_passes(self):
        path = self.dir / "s.json"
        s = workhist.Stats(path)
        for i in range(20):
            self.assertTrue(s.add(KEY, i, 100 + i, "failure" if i > 9 else "success", 1000 + i))
        self.assertFalse(s.add(KEY, 19, 5, "success", 5000))
        self.assertFalse(s.add(KEY, 99, 5, "success", 1))              # older than all that is kept
        self.assertEqual((len(s.samples(KEY)), s.usual(KEY)), (12, (None, 2)))
        s.add(KEY, 50, 200, "success", 6000)
        s.add(KEY, 51, 200, "success", 6001)
        s.add(KEY, 52, 200, "success", 6002)
        s.save()
        again = workhist.Stats(path)
        self.assertEqual((again.samples(KEY), again.usual(KEY), again.fresh), (s.samples(KEY), (200, 3), False))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["s.json"])

    def test_a_damaged_file_is_set_aside(self):
        for i, text in enumerate(("{", "[]", '{"v":9}', '{"v":1,"rows":7}', '{"v":1,"rows":[[["a"],[]],[1,2],null]}', "\x00\xff")):
            path = self.dir / f"{i}.json"
            path.write_text(text, encoding="latin-1")
            s = workhist.Stats(path)
            self.assertEqual((s.keys, s.fresh), ({}, True))
            self.assertTrue(s.add(KEY, 1, 5, "success", 5))
            s.save()
            self.assertEqual(len(workhist.Stats(path).samples(KEY)), 1)
        self.assertTrue((self.dir / "0.json.bad").exists())
        for text in ("{", '{"v":1,"jobs":{"a":7,"b":{"seen":"x"},"c":{"seen":1e10,"work":[{"name":5},{"name":"ok","started":"x"}]}}}'):
            path = self.dir / "stages.json"
            path.write_text(text, encoding="utf-8")
            stages = workhist.Stages(path)
            stages.see("a", "work", [{"name": "Compile", "started": 5}])
            self.assertEqual(stages.of("a")[0]["name"], "Compile")

    def test_a_stage_named_by_its_output_does_not_stay_running(self):
        s = workhist.Stages()
        s.see("a", "log", [{"name": "Scan", "state": "done", "ended": 5}, {"name": "Importing sails", "started": 5}])
        s.see("a", "phase", [{"name": "Importing - Sails", "started": 5}])
        s.see("a", "log", [{"name": "Scan", "state": "done", "ended": 5}, {"name": "Import Sails", "state": "done", "started": 5, "ended": 9}])
        s.see("a", "work", [{"name": "Hulls", "started": 10, "done": 3, "total": 8}])
        rows = s.of("a")
        self.assertEqual([(r["name"], r["state"]) for r in rows], [("Scan", "done"), ("Import Sails", "done"), ("Hulls", "running")])
        self.assertEqual((rows[-1]["done"], rows[-1]["total"]), (3, 8))
        # Its newest known output is an older stage's, and it keeps saying so.
        s.see("a", "log", [{"name": "Scan", "state": "done", "ended": 5}, {"name": "Import Sails", "state": "done", "started": 5, "ended": 9},
                           {"name": "Sails data", "started": 9}])
        self.assertEqual([(r["name"], r["state"]) for r in s.of("a")], [("Scan", "done"), ("Import Sails", "done"), ("Hulls", "running")])

    def test_pace_of_a_count(self):
        now = [0.0]
        w = workhist.Watch(lambda: now[0])

        def go(step, *counts, every=60):
            for n in counts:
                now[0] += every
                w.count("a", step, n)
            return w.pace("a", step)
        self.assertIsNone(go("Hulls", 1, 2, 3, 4, 5))                    # not five minutes yet
        self.assertEqual(go("Hulls", 6, 7, 8), 60)
        self.assertEqual(go("Hulls", 8, 8, 8, 8, 8), 11 * 60 / 7)         # the item it is on takes long: 11 minutes for 6 items and that one
        self.assertIsNone(w.pace("a", "Sails"))
        self.assertIsNone(go("Hulls", 1))                                # it started over
        self.assertIsNone(go("Hulls", None, "x", -1, True))
        self.assertEqual(go("Hulls", 2, 3, 4, 5, every=2400), 2400)      # slower than the window: the last three items
        self.assertIsNone(go("Sails", 9))
        for i in range(500):
            now[0] += 60
            w.count(i, "Hulls", 1)
        self.assertLess(len(w.counts), 220)

    def test_wrong_numbers_are_not_kept(self):
        s = workhist.Stats()
        for seconds, result in ((-1, "success"), (float("nan"), "success"), (float("inf"), "success"), (True, "success"), (5, "skipped")):
            self.assertFalse(s.add(KEY, 1, seconds, result, 5))

    def test_processor_use_needs_four_minutes_without_a_gap(self):
        now = [1000.0]
        w = workhist.Watch(lambda: now[0])
        for _ in range(16):
            w.use("a", 2.0)
            now[0] += 15
        self.assertEqual(w.used("a"), (None, None))
        w.use("a", 4.0)
        self.assertEqual(w.used("a")[1], 4.0)
        now[0] += 300
        w.use("a", 0.0)
        self.assertEqual(w.used("a"), (None, None))


class LocalFiles(Folder):
    def setUp(self):
        super().setUp()
        self.jobs, self.logs, self.other = (self.dir / n for n in ("jobs", "logs", "other"))
        for d in (self.jobs / "studio", self.logs, self.other):
            d.mkdir(parents=True)
        self.said = []
        self.reader = localjobs.LocalJobs({"dir": str(self.jobs), "logFolders": [str(self.logs)]}, self.said.append, host="TIDE-01")

    def data(self, **over):
        return {"v": 1, "id": "film", "source": "studio", "title": "Film", "state": "running", "updatedAt": iso(time.time()), **over}

    def test_a_rewrite_within_one_clock_tick_is_seen(self):
        path = self.jobs / "studio" / "film.json"
        now = time.time()
        for state in ("running", "waiting"):        # as long as each other, and given the same date
            path.write_text(json.dumps(self.data(state=state)), encoding="utf-8")
            os.utime(path, (now, now))
            self.reader._at = 0
            self.assertEqual(self.reader.read()[0][0]["state"], state)

    def test_off_and_wrong_settings(self):
        self.assertEqual(localjobs.LocalJobs(None).read(), ([], []))
        for bad in (True, "x", {}, {"dir": "relative"}, {"dir": r"\\server\share"}, {"dir": 5}):
            self.assertIsNone(localjobs.LocalJobs(bad, self.said.append).dir)
        self.assertEqual(len(self.said), 6)
        drive = str(Path(self.dir.anchor))
        self.assertEqual(localjobs.LocalJobs({"dir": str(self.jobs), "logFolders": [drive, "x", 5]}, self.said.append).log_folders, [])

    def test_quiet_failures_setting(self):
        for bad in (True, "studio", {"studio": True}, 5):
            said = []
            reader = localjobs.LocalJobs({"dir": str(self.jobs), "quietFailures": bad}, said.append)
            self.assertEqual(reader.quiet_failures, set(), bad)
            self.assertEqual(len(said), 1, bad)
        said = []
        reader = localjobs.LocalJobs({"dir": str(self.jobs), "quietFailures": ["studio", "Film-Line", "bad name", 5, "../x", ""]}, said.append)
        self.assertEqual(reader.quiet_failures, {"studio", "film-line"})
        self.assertEqual(len(said), 4)
        self.assertTrue(reader.quiet("FILM-LINE") and reader.quiet("studio") and not reader.quiet("other"))
        self.assertEqual(localjobs.LocalJobs({"dir": str(self.jobs)}).quiet_failures, set())

    def test_needs_person_is_only_true(self):
        for value, want in ((True, True), (False, False), ("true", False), (1, False), (None, False), ([], False)):
            j = localjobs.parse(json.dumps(self.data(needsPerson=value)).encode(), "studio", "film", time.time())
            self.assertIs(j["needs_person"], want, value)

    def test_wrong_optional_fields_are_unknown(self):
        d = self.data(pid="7", startedAt="2026-11-16T10:00:00", progress={"done": -1}, steps="x", waitingFor=[], exitCode=True, commit="zz",
                      quietLimitSeconds="9", kind={}, artifacts={"a": 1}, githubRun={"repo": "../x", "id": 1})
        j = localjobs.parse(json.dumps(d).encode(), "studio", "film", time.time())
        for k in ("pid", "started", "progress", "waiting", "exit_code", "commit", "quiet_limit", "run", "kind"):
            self.assertIsNone(j[k], k)
        self.assertEqual((j["steps"], j["artifacts"]), ([], []))

    def test_times_with_seven_digits_and_empty_lists(self):
        """.NET writes tenths of microseconds, and null where a list is empty."""
        d = self.data(updatedAt="2026-11-16T10:00:01.8095437Z", startedAt="2026-11-16T10:00:00.1234567+00:00", steps=None, artifacts=None,
                      usualSeconds=None, verdict=None, machineWhy="It stays here")
        j = localjobs.parse(json.dumps(d).encode(), "studio", "film", localjobs.when("2026-11-16T11:00:00Z"))
        self.assertAlmostEqual(j["updated"] - j["started"], 1.686, 3)
        self.assertEqual((j["steps"], j["artifacts"], j["usual"], j["verdict"], j["machine_why"]), ([], [], None, None, "It stays here"))
        d["machineWhy"] = ["x"]
        self.assertIsNone(localjobs.parse(json.dumps(d).encode(), "studio", "film", localjobs.when("2026-11-16T11:00:00Z"))["machine_why"])

    def test_files_that_cannot_be_trusted(self):
        for over in ({"v": 2}, {"v": True}, {"id": "x"}, {"source": "x"}, {"state": "odd"}, {"title": ""}, {"updatedAt": "now"}, {"updatedAt": iso(time.time() + 900)}):
            with self.assertRaises(localjobs.Bad):
                localjobs.parse(json.dumps(self.data(**over)).encode(), "studio", "film", time.time())

    def test_too_many_files_and_old_ones(self):
        long_ago = iso(time.time() - 90000)
        (self.jobs / "studio" / "old.json").write_text(json.dumps(self.data(id="old", state="done", endedAt=long_ago, updatedAt=long_ago)), encoding="utf-8")
        self.assertEqual(self.reader.read(), ([], []))
        for i in range(localjobs.MAX_FILES + 5):
            (self.jobs / "studio" / f"j{i}.json").write_text(json.dumps(self.data(id=f"j{i}")), encoding="utf-8")
        self.reader._at = 0
        jobs, problems = self.reader.read()
        self.assertLessEqual(len(jobs), localjobs.MAX_FILES)
        self.assertIn("only the newest", problems[0][1])

    def test_only_logs_inside_the_allowed_folder(self):
        good, bad = self.logs / "a.log", self.other / "b.log"
        good.write_text("one\ntwo\n", encoding="utf-8")
        bad.write_text("no\n", encoding="utf-8")
        (self.logs / "notes.db").write_text("no\n", encoding="utf-8")
        self.assertEqual(self.reader.tail(str(good), 1)["lines"], ["two"])
        tricks = [str(bad), str(self.logs / ".." / "other" / "b.log"), str(self.logs), "a.log", str(self.logs / "notes.db"), str(good) + ":x.log",
                  "\\\\?\\" + str(good), r"\\server\share\a.log", str(self.logs / "none.log"), "", None]
        link = self.logs / "link"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.other), str(link))
        else:
            link.symlink_to(self.other)
        tricks.append(str(link / "b.log"))
        for path in tricks:
            self.assertIsNone(self.reader.tail(path, 5), path)
        (self.logs / "wide.log").write_text("tide\nhigh\n", encoding="utf-16")
        self.assertEqual(self.reader.tail(str(self.logs / "wide.log"), 9)["lines"], ["tide", "high"])
        (self.logs / "binary.log").write_bytes(b"a\0b")
        self.assertIsNone(self.reader.tail(str(self.logs / "binary.log"), 9))

    def test_a_large_log_gives_its_tail(self):
        path = self.logs / "big.log"
        path.write_text("".join(f"line {i}\n" for i in range(200000)), encoding="utf-8")
        got = self.reader.tail(str(path), 200)
        self.assertEqual((len(got["lines"]), got["lines"][-1], got["truncated"]), (200, "line 199999", True))

    def test_a_log_can_grow_and_go_while_it_is_read(self):
        path = self.logs / "a.log"
        path.write_text("one\n", encoding="utf-8")
        with sysinfo.open_shared(path) as f:
            with open(path, "a", encoding="utf-8") as w:
                w.write("two\n")
            path.unlink()
            self.assertEqual(f.read().split(), [b"one", b"two"])

    def test_another_machines_process_is_unknown(self):
        now = time.time()
        for machine, expect in (("TIDE-01", True), ("QUAY", None), (None, None)):
            j = localjobs.parse(json.dumps(self.data(pid=os.getpid(), pidStartedAt=iso(now), machine=machine)).encode(), "studio", "film", now)
            with mock.patch.object(self.reader, "alive", lambda pid, start: True):
                self.assertEqual(self.reader.life(j)["alive"], expect)


class Process(unittest.TestCase):
    def test_alive_dead_and_reused_number(self):
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        p = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, **flags)
        try:
            got = sysinfo._times(p.pid)
            if not got:
                self.skipTest("this system does not tell when a process started")
            self.assertTrue(sysinfo.process_alive(p.pid, got[0]))
            self.assertFalse(sysinfo.process_alive(p.pid, got[0] - 60))        # the same number, another process
            self.assertIsNone(sysinfo.process_alive(p.pid, None))
        finally:
            p.communicate(b"\n", timeout=30)
        self.assertFalse(sysinfo.process_alive(p.pid, got[0]))
        for bad in (0, -1, "7", None, True, 2 ** 40):
            self.assertIsNone(sysinfo.process_alive(bad, 1.0))

    def test_cores_of_a_tree_and_the_busiest_others(self):
        now, cpu = [100.0], {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0}
        table = {1: (0, "job.exe"), 2: (1, "compiler.exe"), 3: (0, "game.exe"), 4: (2, "old.exe")}
        starts = {1: 10.0, 2: 20.0, 3: 5.0, 4: 1.0}          # 4 is older than 2: not really its child
        m = sysinfo.CpuMeter(lambda: table, lambda pid: (starts[pid], cpu[pid]), lambda: now[0])
        m.sample()
        self.assertIsNone(m.tree(1))
        now[0] += 10
        cpu.update({1: 5.0, 2: 20.0, 3: 80.0, 4: 1.0})
        m.sample()
        self.assertEqual((m.tree(1), m.busiest(besides=1)), (2.5, [{"name": "game.exe", "cores": 8.0}]))
        self.assertIsNone(m.tree(99))

    def test_an_unreadable_child_is_never_idle(self):
        now, cpu = [100.0], {1: 0.0, 3: 0.0}
        table = {1: (0, "wrapper.exe"), 2: (1, "service-build.exe"), 3: (0, "other.exe")}
        m = sysinfo.CpuMeter(lambda: table, lambda pid: (10.0, cpu[pid]) if pid in cpu else None, lambda: now[0])
        m.sample()
        now[0] += 10
        m.sample()
        self.assertEqual((m.tree(1), m.tree(3)), (None, 0.0))
        now[0] += 10
        cpu[1] = 20.0                                         # busy enough by itself: at least this much
        m.sample()
        self.assertEqual(m.tree(1), 2.0)


class Watched(Folder):
    CONF = [{"stage": "Import art", "file": "Import*.log", "folder": "Saved", "line": r"^DONE (\w+)", "total": r"^TOTAL (\d+)", "done": "^ALL DONE",
             "quietLimitSeconds": 900}]

    def test_counts_from_settings_only(self):
        (self.dir / "Saved").mkdir()
        log = self.dir / "Saved" / "Import1.log"
        meter = SimpleNamespace(sample=lambda: None, tree=lambda pid: 1.5, busiest=lambda **k: [{"name": "game.exe", "cores": 9.0}])
        w = jobwatch.JobWatch(self.CONF, meter=meter)
        start = time.time() - 60
        log.write_text("TOTAL 3\nDONE boat\nDONE boat\nDONE dock\nDONE ha", encoding="utf-8")
        got = w.observe(7, [str(self.dir)], start)
        s = got["stages"][0]
        self.assertEqual((s["name"], s["state"], s["done"], s["total"], s["quiet_limit"], got["cpu_cores"], got["busy_with"][0]["name"]),
                         ("Import art", "running", 2, 3, 900, 1.5, "game.exe"))
        with open(log, "a", encoding="utf-8") as f:
            f.write("rbor\nALL DONE\n")
        s = w.observe(7, [str(self.dir)], start)["stages"][0]
        self.assertEqual((s["state"], s["done"]), ("done", 3))
        self.assertNotIn(self.dir.name, json.dumps(got))
        self.assertNotIn("stages", w.observe(7, [str(self.dir)], time.time() + 60))      # an earlier job's file
        self.assertNotIn("stages", jobwatch.JobWatch(None, meter=meter).observe(7, [str(self.dir)], start))

    METER = SimpleNamespace(sample=lambda: None, tree=lambda pid: None, busiest=lambda **k: [])

    def look(self, start=60, **k):
        return jobwatch.JobWatch(meter=self.METER, **k).observe(7, str(self.dir), time.time() - start)

    def test_a_build_log_counts_without_settings(self):
        logs = self.dir / "Saved" / "Logs"
        logs.mkdir(parents=True)
        log = logs / "Build_Harbor.log"
        log.write_text("Building\n[7/89] Compile [x64] Dock.cpp\n[8/89] Compile [x64] D:\\My Work\\Hull.cpp -DKEY=abc\n[9/8", encoding="utf-8")
        got = self.look()
        self.assertEqual({k: got["log"][k] for k in ("done", "total", "unit", "step")}, {"done": 8, "total": 89, "unit": "steps", "step": "Compile Hull.cpp"})
        self.assertNotIn(self.dir.name, json.dumps(got))
        self.assertNotIn("log", self.look(start=-60))                     # an earlier job's log
        self.assertNotIn("log", self.look(logs=False))
        self.assertNotIn("log", self.look(logs=[{"folder": "out", "file": "*.log"}]))
        self.assertEqual(self.look(logs=[{"folder": "Saved/Logs", "file": "Build*.log", "line": r"^\[(\d+)/(\d+)\]"}])["log"]["step"], "")
        old = time.time() - 600
        os.utime(log, (old, old))                                         # a later log that counts nothing: another part of the job
        (logs / "Cook.log").write_text("Cooking\n[12/5] no count\n", encoding="utf-8")
        got = self.look(start=3600)["log"]
        self.assertEqual((got["file"], got["line"], "done" in got), ("Cook.log", "no count", False))
        (logs / "Cook.log").write_bytes(b"\xff\xfe" + "[3/4] Pack\r\n".encode("utf-16-le"))
        self.assertEqual(self.look()["log"]["step"], "Pack")
        said = []
        self.assertEqual(jobwatch.build_logs([{"file": "../x"}, {"file": "x", "folder": "/up"}, {"file": "x", "line": "one"}, 5], said.append), [])
        self.assertEqual(len(said), 4)

    def test_any_newest_log_gives_its_name_and_last_line(self):
        logs = self.dir / "Saved" / "Logs"
        logs.mkdir(parents=True)
        (logs / "Import-01234567-89ab-cdef-0123-456789abcdef.log").write_text(
            "[2026.12.01-10.00.00:123][  0]LogImport: Sail 4 read from D:/Harbor/sails/four.fbx, token=abc\n[2026.12.01-10.00.01:123][  1]\n=====\nhalf a li", encoding="utf-8")
        (logs / "Older.log").write_text("Old\n", encoding="utf-8")
        os.utime(logs / "Older.log", (time.time() - 30, time.time() - 30))
        got = self.look()["log"]
        self.assertEqual(got["file"], "Import.log")
        self.assertNotIn("abc", json.dumps(got))
        self.assertEqual(got.get("line"), None)                           # the only line that says something held a credential
        with open(next(logs.glob("Import*")), "a", encoding="utf-8") as f:
            f.write("ne\n[2026.12.01-10.00.02:123][  2]LogImport: Sail 5 read from D:/Harbor/sails/five.fbx\n")
        self.assertEqual(self.look()["log"]["line"], "LogImport: Sail 5 read from [a folder]")
        with mock.patch.multiple(jobwatch, clean=None, scrub_log=None):   # a machine without privacy.py sends no text
            self.assertEqual(list(self.look()["log"]), ["at"])

    def test_the_repository_of_a_checkout_or_worktree(self):
        main, tree = self.dir / "main", self.dir / "slot"
        (main / ".git" / "worktrees" / "slot").mkdir(parents=True)
        (tree / "Saved").mkdir(parents=True)
        (main / ".git" / "config").write_text('[core]\n\tbare = false\n[remote "fork"]\n\turl = https://github.com/Someone/Else.git\n[remote "origin"]\n'
                                              '\tfetch = x\n\turl = https://user:pass@github.com/Tidewater-Games/Harbor.git\n', encoding="utf-8")
        (main / ".git" / "worktrees" / "slot" / "commondir").write_text("../..\n", encoding="utf-8")
        (tree / ".git").write_text(f"gitdir: {(main / '.git' / 'worktrees' / 'slot').as_posix()}\n", encoding="utf-8")
        for folder in (main, tree, tree / "Saved"):
            self.assertEqual(jobwatch.repository(str(folder)), "Tidewater-Games/Harbor")
        (main / ".git" / "config").write_text('[remote "origin"]\n\tfetch = x\n[remote "b"]\n\turl = https://github.com/A/B\n', encoding="utf-8")
        self.assertIsNone(jobwatch.repository([str(tree)]))
        self.assertIsNone(jobwatch.repository(["relative", 5, "//share/x"]))

    def test_wrong_settings_are_left_out(self):
        said = []
        bad = [5, {}, {"stage": "a", "file": "..\\x", "line": "x"}, {"stage": "a", "file": "x", "folder": "../up", "line": "x"},
               {"stage": "a", "file": "x", "line": "("}, {"stage": "a", "file": "x"}]
        self.assertEqual(len(jobwatch.patterns(bad + self.CONF, said.append)), 1)
        self.assertEqual(len(said), len(bad))


class Download(unittest.TestCase):
    """GitHub's sign-in must never reach the storage host."""
    def fetch(self, location, code=302):
        seen = []

        class Opener:
            def open(self, req, timeout=0):
                seen.append((req.full_url, req.get_header("Authorization")))
                if len(seen) == 1:
                    h = Message()
                    h["Location"] = location
                    raise urllib.error.HTTPError(req.full_url, code, "x", h, io.BytesIO())
                return io.BytesIO(b"log")
        client = SimpleNamespace(ssl_context=object(), token=lambda: "made-up", _limits=lambda h: None)
        with mock.patch.object(runlog.urllib.request, "build_opener", lambda *a: Opener()), \
                mock.patch.object(runlog.urllib.request, "HTTPSHandler", lambda **k: None):
            try:
                runlog.download(client, "Tidewater-Games/Harbor", 7).close()
            except runlog.NoLog:
                seen.append("refused")
        return seen

    def test_only_the_known_storage_host_and_no_sign_in(self):
        good = "https://x.blob.core.windows.net/log?a=1"
        self.assertEqual(self.fetch(good)[1:], [(good, None)])
        for bad in ("http://x.blob.core.windows.net/a", "https://other.example/a", "https://blob.core.windows.net.other.example/",
                    "https://a@x.blob.core.windows.net/", "file:///c:/x", ""):
            self.assertEqual(self.fetch(bad)[1:], ["refused"], bad)
        self.assertEqual(self.fetch(good, 404)[1:], ["refused"])

    def test_limits(self):
        now, calls = [1000.0], []
        client = SimpleNamespace(remaining=5000, wait_until=0)
        logs = runlog.RunLogs(client, lambda: now[0], lambda c, r, j: calls.append(j) or io.BytesIO(b"x\n"))
        for j in range(runlog.PER_MINUTE):
            logs.step("a/b", j, [], None, 5)
        with self.assertRaises(runlog.NoLog):
            logs.step("a/b", 99, [], None, 5)
        now[0] += 61
        client.remaining = 10
        with self.assertRaises(runlog.NoLog):
            logs.step("a/b", 99, [], None, 5)
        self.assertEqual(len(calls), runlog.PER_MINUTE)


class Text(unittest.TestCase):
    def test_credentials_paths_and_control_characters_go(self):
        for s, gone in (("ghp_" + "a" * 36, "aaaa"), ("Authorization: Bearer made.up.value", "made"), ("https://me:made-up@example.com/x", "made-up"),
                        ('"api_key": "made-up"', "made-up"), ("DB_PASSWORD=made-up", "made-up"), (r"open C:\Users\Some One\x\y.txt now", "Some One"),
                        (r"\\nas\share\a", "nas"), ("/home/someone/x", "someone"), ("https://x.example/a?sig=madeup&b=1", "madeup"), ("a\x1b[31mb\u202e", "\u202e")):
            self.assertNotIn(gone, privacy.clean(s) + privacy.scrub_log([s])[0], s)
        self.assertEqual(privacy.clean("Boats: leave / arrive"), "Boats: leave / arrive")
        self.assertEqual([privacy.clean(x) for x in (None, "", " \n", {}, [], True)], [None] * 6)

    def test_a_private_key_goes_whole(self):
        key = ["-----BEGIN " + "RSA PRIVATE KEY-----", "MADEUP", "-----END " + "RSA PRIVATE KEY-----"]
        self.assertNotIn("MADEUP", privacy.scrub_log(["a", *key, "b"]))
        self.assertNotIn("MADEUP", privacy.scrub_log(key[1:] + ["b"]))

    def test_very_long_lines_are_quick(self):
        start = time.perf_counter()
        for s in ("a" * 10 ** 6, "\\" * 10 ** 5, "C:\\" * 30000, "x@" * 50000, "token" * 20000, "/home/" * 20000):
            self.assertLessEqual(len(privacy.clean(s) or ""), 200)
            privacy.scrub_log([s])
        self.assertLess(time.perf_counter() - start, 5)

    def test_hidden_names(self):
        p = privacy.Privacy({"Lantern": "summary", "Tidewater": {"level": "summary", "match": ["tide-"]}, "Harbor": "full", "Pier": "sumary"},
                            {"Lantern": ["Studio/Glow"]})
        self.assertEqual([p.of(x) for x in ("Studio/Glow", "glow", "the LANTERN place", "tide-7 build", "Glowing", "Harbor", "pier", "", None)],
                         ["Lantern", "Lantern", "Lantern", "Tidewater", None, None, "Pier", None, None])
        got = p.prune({"prs": [{"repo": "Studio/Glow", "title": "x"}, {"repo": "Studio/Harbor", "title": "y"}],
                       "machines": [{"name": "Slipway", "activities": [{"title": "Lantern secret plan", "since": "s", "detail": "d"}]}],
                       "by": {"Studio/Glow": 1, "a": 2}})
        self.assertEqual(got, {"prs": [{"repo": "Studio/Harbor", "title": "y"}], "by": {"a": 2}, "machines": [
            {"name": "Slipway", "activities": [{"kind": "working", "title": "Lantern", "since": "s", "detail": ""}]}]})


if __name__ == "__main__":
    unittest.main()

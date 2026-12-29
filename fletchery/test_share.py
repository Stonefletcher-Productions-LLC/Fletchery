"""A share of the CPU for background work (share.py). Temporary folders only: this machine's own queue is never looked at.
Nothing here keeps more than two threads busy, or for longer than a few seconds."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import localjobs  # noqa: E402
import machine_queue as mq  # noqa: E402
import share  # noqa: E402
import stuck  # noqa: E402

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
SLEEP = [sys.executable, "-S", "-c", "import time; time.sleep(60)"]


class ShareCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FLETCHERY_", "LS_"))}
        env.update(ProgramData=str(self.root / "ProgramData"), FLETCHERY_QUEUE_FOLDER=str(self.root / "q"))
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.paths = mq.beside(self.root / "q" / "heavy.json", "test")
        self.paths.folder.mkdir()
        self.state = share.State(self.paths)
        self.setting(4)

    def setting(self, threads) -> None:
        path = self.root / "ProgramData" / "Fletchery" / "queue.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"folder": str(self.root / "q"), "backgroundThreads": threads}), encoding="utf-8")
        # One number for every machine that runs this, and for one that is not Windows and has no settings file.
        for target, value in (("os.cpu_count", lambda: 16), ("share.mq.config_file", lambda: path)):
            patch = mock.patch(target, value)
            patch.start()
            self.addCleanup(patch.stop)

    def hold(self, on: bool = True) -> None:
        if on:
            self.paths.lease.write_text(json.dumps({"owner": "ci", "runId": "7", "purpose": "a big build"}), encoding="utf-8")
        else:
            self.paths.lease.unlink()

    def process(self, command=None, **kwargs) -> subprocess.Popen:
        p = subprocess.Popen(command or SLEEP, creationflags=NO_WINDOW, **kwargs)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def ask(self, title="Bake", owner=None, threads=0, ticket=""):
        return share.ask(title, "Harbor", os.getpid() if owner is None else owner, threads, ticket)

    def edit(self, ticket: str, **fields) -> None:
        path = self.state.folder / f"{ticket}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **fields}), encoding="utf-8")

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = share.main(list(args))
        return code, out.getvalue(), err.getvalue()


class Budget(ShareCase):
    def test_setting_and_default(self):
        self.assertEqual(share.background_threads(), 4)
        for cpus, want in ((20, 5), (12, 3), (4, 2), (1, 1)):
            self.setting(None)
            self.assertEqual(share.background_threads(cpus), want)
        self.setting(99)
        self.assertEqual(share.background_threads(), 16)

    def test_a_wrong_setting_starts_nothing(self):
        for bad in (0, -2, "4", True, 2.5):
            self.setting(bad)
            with self.assertRaises(share.ShareError, msg=bad):
                share.background_threads()

    def test_a_hold_halves_it(self):
        self.hold()
        self.assertEqual(share.budget(self.paths), (2, 4, "a big build"))
        self.setting(1)
        self.assertEqual(share.budget(self.paths)[0], 1)
        self.setting(4)
        for text in ("{", "{}"):                                 # a hold that cannot be read, or says nothing, is a hold
            self.paths.lease.write_text(text, encoding="utf-8")
            self.assertEqual(share.budget(self.paths)[0], 2)
        self.hold(False)
        self.assertEqual(share.budget(self.paths), (4, 4, ""))


class Tickets(ShareCase):
    def test_go_wait_and_done(self):
        code, a = self.ask(threads=3)
        self.assertEqual((code, a["answer"], a["threads"]), (0, "go", 3))
        code, b = self.ask("Second", threads=2)
        self.assertEqual((code, b["answer"]), (10, "wait"))
        self.assertIn("Bake (3)", b["reason"])
        self.assertEqual(self.ask(ticket=a["ticket"])[1]["threads"], 3)
        self.assertEqual(self.ask(ticket=b["ticket"])[0], 10)
        self.assertEqual(share.done(a["ticket"])[0], 0)
        self.assertEqual(self.ask(ticket=b["ticket"])[1]["threads"], 2)
        self.assertEqual(self.ask(ticket=a["ticket"])[0], 11)
        self.assertEqual(share.done(a["ticket"])[0], 11)
        self.assertEqual(share.done("0" * 12)[0], 11)

    def test_first_come_first_served(self):
        a, b, c = (self.ask(t, threads=n)[1] for t, n in (("A", 3), ("B", 4), ("C", 1)))
        self.assertEqual(c["answer"], "wait", "a small one does not pass a large one that came first")
        share.done(a["ticket"])
        self.assertEqual(self.ask(ticket=c["ticket"])[0], 10)
        self.assertEqual(self.ask(ticket=b["ticket"])[0], 0)
        share.done(b["ticket"])
        self.assertEqual(self.ask(ticket=c["ticket"])[0], 0)

    def test_one_that_no_longer_asks_does_not_block_the_line(self):
        self.ask("A", threads=3)
        b, c = self.ask("B", threads=4)[1], self.ask("C", threads=1)[1]
        self.edit(b["ticket"], seenUtc="2026-01-01T00:00:00Z")
        self.assertEqual(self.ask(ticket=c["ticket"])[0], 0)
        self.assertEqual(self.ask(ticket=b["ticket"])[0], 10)

    def test_expiry(self):
        a = self.ask(threads=4)[1]
        self.edit(a["ticket"], expiresUtc="2026-01-01T00:00:00Z")
        self.assertEqual(self.ask("Next", threads=4)[0], 0)
        code, answer = self.ask(ticket=a["ticket"])
        self.assertEqual(code, 11)
        self.assertIn("time ran out", answer["reason"])

    def test_the_owner_is_gone(self):
        owner = self.process()
        a = self.ask(owner=owner.pid, threads=4)[1]
        self.assertEqual(self.ask("Next", threads=4)[0], 10)
        owner.kill()
        owner.wait()
        self.assertEqual(self.ask("Next", threads=4)[0], 10, "the first one that waited goes first")
        self.assertEqual(len(share.running(self.state.present())), 0)
        self.assertEqual(self.ask(ticket=a["ticket"])[0], 11)

    def test_a_process_number_that_was_used_again(self):
        a = self.ask(threads=4)[1]
        self.edit(a["ticket"], processStartUtc="2026-01-01T00:00:00Z")
        self.assertEqual(self.ask("Next", threads=4)[0], 0)

    def test_wrong_calls(self):
        gone = self.process([sys.executable, "-S", "-c", ""])
        gone.wait()
        a = self.ask()[1]
        other = self.process()
        for args in (("ask",), ("ask", "--title", "x"), ("ask", "--owner-pid", "1"), ("ask", "--title", "x", "--owner-pid", "x"),
                     ("ask", "--title", "x", "--owner-pid", str(gone.pid)), ("ask", "--ticket", "../x"), ("done",), ("done", "--ticket", ".."),
                     ("ask", "--title", "x", "--owner-pid", str(os.getpid()), "--threads", "0"), ("ask", "--nonsense"),
                     ("ask", "--ticket", a["ticket"], "--owner-pid", str(other.pid))):
            code, out, _ = self.call(*args)
            self.assertEqual((code, json.loads(out)["answer"], out.count("\n")), (1, "error", 1), args)
        self.setting("many")
        self.assertEqual(self.call("ask", "--title", "x", "--owner-pid", str(os.getpid()))[0], 1)

    def test_a_hold_while_tickets_run(self):
        a, b = self.ask("A", threads=2)[1], self.ask("B", threads=2)[1]
        self.hold()
        self.assertEqual([self.ask(ticket=t["ticket"])[1]["threads"] for t in (a, b)], [1, 1])
        self.assertEqual(self.ask("C", threads=1)[0], 10)
        self.hold(False)
        self.assertEqual(self.ask(ticket=a["ticket"])[1]["threads"], 2)

    def test_a_large_one_during_a_hold_gets_half_instead_of_never(self):
        self.hold()
        code, a = self.ask(threads=4)
        self.assertEqual((code, a["threads"]), (0, 2))

    def test_fewer_threads_later(self):
        a = self.ask(threads=4)[1]
        self.assertEqual(self.ask(ticket=a["ticket"], threads=1)[1]["threads"], 1)
        self.assertEqual(self.ask(ticket=a["ticket"], threads=4)[1]["threads"], 1)
        self.assertEqual(self.ask("Next", threads=3)[0], 0)

    def test_busy_lock_is_wait_and_a_dead_process_lets_go(self):
        code = ("import sys,time; sys.path.insert(0, sys.argv[1])\nimport share, machine_queue as mq\n"
                "with share.State(mq.resolve()).lock():\n print('in', flush=True)\n time.sleep(60)")
        p = self.process([sys.executable, "-c", code, str(HERE)], stdout=subprocess.PIPE)
        self.addCleanup(p.stdout.close)
        self.assertEqual(p.stdout.readline().strip(), b"in")
        real = share.State.lock
        with mock.patch.object(share.State, "lock", lambda s: real(s, 0.1)):
            self.assertEqual(self.ask()[0], 10)
        p.kill()
        p.wait()
        self.assertEqual(self.ask()[0], 0)

    def test_foreign_and_damaged_files_do_not_block(self):
        self.ask(threads=1)
        for name, text in (("a" * 12, "{"), ("b" * 12, "[]"), ("c" * 12, json.dumps({"id": "c" * 12, "threads": "9"})), ("notes", "x")):
            (self.state.folder / f"{name}.json").write_text(text, encoding="utf-8")
        self.assertEqual(self.ask(threads=3)[0], 0)

    def test_many_at_once_never_get_more_than_the_budget(self):
        got = []
        threads = [threading.Thread(target=lambda: got.append(self.ask(threads=1))) for _ in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(code for code, _ in got), [0] * 4 + [10] * 8)
        self.assertEqual(sorted(r["order"] for r in self.state.load()), list(range(1, 13)))


class View(ShareCase):
    def read(self):
        reader = localjobs.LocalJobs({"dir": str(self.root)}, shares=share.jobs)
        jobs, problems = reader.read()
        return reader, {j["title"]: j for j in jobs if j["source"] == share.SOURCE}, problems

    def test_running_waiting_and_ended(self):
        a = self.ask("A", threads=4)[1]
        self.ask("B", threads=1)
        reader, jobs, _ = self.read()
        self.assertEqual({t: j["state"] for t, j in jobs.items()}, {"A": "running", "B": "waiting"})
        self.assertEqual((jobs["A"]["project"], jobs["A"]["steps"][0]["name"]), ("Harbor", "4 of 4 background threads"))
        self.assertIn("behind A (4)", jobs["B"]["waiting"]["reason"])
        self.assertTrue(stuck.NORMAL_WAIT.search(jobs["B"]["waiting"]["reason"]))
        self.assertTrue(reader.life(jobs["A"])["alive"])
        share.done(a["ticket"])
        self.assertEqual(self.read()[1]["A"]["state"], "done")

    def test_a_dead_one_is_not_running(self):
        owner = self.process()
        self.ask("A", owner=owner.pid)
        owner.kill()
        owner.wait()
        job = self.read()[1]["A"]
        self.assertEqual(job["state"], "cancelled")
        self.assertIn("process ended", job["verdict"])
        self.assertTrue(list(self.state.folder.glob("*.json")), "looking changes nothing")

    def test_without_a_queue_or_without_local_jobs(self):
        del os.environ["FLETCHERY_QUEUE_FOLDER"]
        with mock.patch("share.mq.config_file", lambda: None):
            self.assertEqual(share.jobs(), [])
        self.assertEqual(localjobs.LocalJobs(None, shares=lambda *a: self.fail("off is off")).read(), ([], []))

    def test_only_recent_ended_ones_stay(self):
        for i in range(4):
            share.done(self.ask(str(i))[1]["ticket"])
        with mock.patch.object(share, "MAX_ENDED", 2):
            share.done(self.ask("last")[1]["ticket"])
        kept: dict = {}
        self.assertEqual(len(share.jobs(kept=kept)), 2)
        self.assertEqual(len(kept), 2)


@unittest.skipUnless(os.name == "nt", "job objects are Windows'")
class Run(ShareCase):
    def python(self, code: str, *args) -> list[str]:
        return [sys.executable, "-S", "-c", code, *map(str, args)]

    def wrapper(self, *args, **kwargs) -> subprocess.Popen:
        return self.process([sys.executable, str(HERE / "cli.py"), "share", *map(str, args)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, **kwargs)

    def finish(self, p: subprocess.Popen) -> tuple[int, str, str]:
        out, err = p.communicate(timeout=90)
        return p.returncode, out, err

    def until(self, check, seconds: float = 30):
        end = time.monotonic() + seconds
        while not (got := check()):
            self.assertLess(time.monotonic(), end, "it did not come")
            time.sleep(0.05)
        return got

    def test_exit_codes_output_and_settings(self):
        code = "import os,sys; print(*(os.environ[k] for k in sys.argv[2:])); sys.stdout.flush(); os._exit(int(sys.argv[1]))"
        for want in (0, 7, -1073741819):
            got, out, err = self.finish(self.wrapper("--threads", 3, "--title", "Check", "--", *self.python(code, want, *share.THREAD_SETTINGS)))
            self.assertEqual((got, out.split()), (want % 2 ** 32, ["3"] * 5), err)
        self.assertEqual(self.state.load(), [])
        ended = {j["exitCode"]: j["state"] for j in share.jobs()}
        self.assertEqual(ended, {0: "done", 7: "failed", -1073741819: "failed"})

    def test_nothing_starts(self):
        mark = self.root / "ran"
        command = self.python("import sys; open(sys.argv[1], 'w')", mark)
        for args in (["--threads", "1", "--title", "x"], ["--threads", "0", "--title", "x", "--", *command], ["--title", "x", "--", *command],
                     ["--threads", "1", "--", *command], ["--threads", "1", "--title", "x", "--", "no-such-program-here"],
                     ["--threads", "1", "--title", "x", "--wait-minutes", "-1", "--", *command], command):
            self.assertEqual(self.call(*args)[0], 2, args)
        self.ask(threads=4)
        code, _, err = self.call("--threads", "1", "--title", "x", "--wait-minutes", "0", "--", *command)
        self.assertEqual(code, 2)
        self.assertIn("behind Bake (4)", err)
        self.assertEqual(len(self.state.load()), 1)
        self.assertFalse(mark.exists())

    def test_windows_says_no(self):
        mark = self.root / "ran"
        command = self.python("import sys; open(sys.argv[1], 'w')", mark)

        def refuse(name):
            real = share.Job.__init__

            def made(job):
                real(job)
                k = job.k

                class Kernel:
                    def __getattr__(self, n):
                        if n == name:
                            return lambda *a: job.c.set_last_error(5) or 0
                        return getattr(k, n)
                job.k = Kernel()
            return mock.patch.object(share.Job, "__init__", made)

        for name, words in (("SetInformationJobObject", "processor limit"), ("AssignProcessToJobObject", "in its job object")):
            with refuse(name):
                code, _, err = self.call("--threads", "1", "--title", "x", "--", *command)
            self.assertEqual(code, 2)
            self.assertIn(words, err)
            self.assertIn("error 5", err)
        time.sleep(0.3)
        self.assertFalse(mark.exists())
        self.assertEqual(self.state.load(), [])

    def test_a_program_that_wants_two_threads_gets_one(self):
        # Two busy processes for three seconds, under a share of one: children count too.
        burn = "import time\ne = time.time() + 3\nwhile time.time() < e: pass\nprint(time.process_time())"
        code = ("import subprocess, sys\nps = [subprocess.Popen([sys.executable, '-S', '-c', sys.argv[1]], stdout=subprocess.PIPE) for _ in 'ab']\n"
                "print(sum(float(p.communicate()[0]) for p in ps) / 3)")
        got, out, err = self.finish(self.wrapper("--threads", 1, "--title", "Burn", "--", *self.python(code, burn)))
        self.assertEqual(got, 0, err)
        self.assertLess(float(out), 1.3)

    def test_priority_also_for_a_child_that_asks_for_more(self):
        code = "import ctypes; k = ctypes.WinDLL('kernel32'); k.GetCurrentProcess.restype = ctypes.c_void_p; print(k.GetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess())))"
        outer = "import subprocess, sys; print(subprocess.run([sys.executable, '-S', '-c', sys.argv[1]], creationflags=0x20, capture_output=True, text=True).stdout)"
        _, out, err = self.finish(self.wrapper("--threads", 1, "--title", "x", "--", *self.python(outer, code)))
        self.assertEqual(out.strip(), str(0x4000), err)

    def test_the_wrapper_is_killed(self):
        note = self.root / "child"
        code = "import subprocess, sys, time\np = subprocess.Popen([sys.executable, '-S', '-c', 'import time; time.sleep(60)'])\nopen(sys.argv[1], 'w').write(str(p.pid))\ntime.sleep(60)"
        p = self.wrapper("--threads", 4, "--title", "Killed", "--", *self.python(code, note))
        child = int(self.until(lambda: note.exists() and note.read_text()))
        mq.process_started(child)                      # it runs
        self.assertEqual(self.ask()[0], 10)
        p.kill()
        p.communicate()

        def over():
            try:
                mq.process_started(child)
            except ProcessLookupError:
                return True
        self.until(over)
        self.assertEqual([j["state"] for j in share.jobs() if j["title"] == "Killed"], ["cancelled"])
        self.assertEqual(share.running(self.state.present()), [])

    def test_stopped_by_hand(self):
        real = subprocess.Popen.wait
        calls = []

        def wait(p, timeout=None):
            if timeout == 0.5:
                calls.append(p)
                raise KeyboardInterrupt
            return real(p, timeout)
        with mock.patch.object(subprocess.Popen, "wait", wait):
            code, _, err = self.call("--threads", "1", "--title", "x", "--", *SLEEP)
        self.assertEqual(code, 130)
        self.assertIn("stopped", err)
        calls[0].wait(10)
        self.assertEqual(self.state.load(), [])

    def test_what_the_command_leaves_behind_ends_too(self):
        code = "import subprocess, sys; print(subprocess.Popen([sys.executable, '-S', '-c', 'import time; time.sleep(60)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)"
        got, out, err = self.finish(self.wrapper("--threads", 1, "--title", "x", "--", *self.python(code)))
        self.assertEqual(got, 0, err)

        def over():
            try:
                mq.process_started(int(out))
            except ProcessLookupError:
                return True
        self.until(over, 10)

    def test_a_share_inside_a_share_does_not_wait_for_itself(self):
        inner = [sys.executable, str(HERE / "cli.py"), "share", "--threads", "4", "--title", "inner", "--wait-minutes", "0", "--",
                 *self.python("import os, sys; print(os.environ['FLETCHERY_THREADS']); sys.exit(5)")]
        got, out, err = self.finish(self.wrapper("--threads", 3, "--title", "outer", "--", *inner))
        self.assertEqual((got, out.strip()), (5, "3"), err)

    def test_a_hold_lowers_the_limit_and_its_end_restores_it(self):
        limits, real = [], share.Job.limit

        def limit(job, threads, cpus=None):
            limits.append(threads)
            real(job, threads, cpus)
            if limits[2:] == [2.0]:
                self.hold(False)
        stop = self.root / "stop"
        code = "import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.05)"
        result = []
        with mock.patch.object(share.Job, "limit", limit), mock.patch.object(share, "say", lambda text: None):
            t = threading.Thread(target=lambda: result.append(share.run(4, "x", "", 1, self.python(code, stop), poll=0.05)))
            t.start()
            self.until(lambda: len(limits) >= 2)
            self.hold()
            self.until(lambda: len(limits) >= 4)
            stop.touch()
            t.join(30)
        self.assertEqual((limits, result), ([4, 4.0, 2.0, 4.0], [0]))

    def test_several_wrappers_take_turns(self):
        self.setting(2)
        log = self.root / "log"
        log.mkdir()
        code = "import os, sys, time\na = time.time(); time.sleep(0.6); open(os.path.join(sys.argv[1], sys.argv[2]), 'w').write(f'{a} {time.time()}')"
        ps = [self.wrapper("--threads", 1, "--title", f"n{i}", "--", *self.python(code, log, i)) for i in range(5)]
        for p in ps:
            got, _, err = self.finish(p)
            self.assertEqual(got, 0, err)
        spans = [tuple(map(float, f.read_text().split())) for f in log.iterdir()]
        self.assertEqual(len(spans), 5)
        self.assertLessEqual(max(sum(a <= at < b for a, b in spans) for at, _ in spans), 2)
        self.assertEqual(self.state.load(), [])


if __name__ == "__main__":
    unittest.main()

"""The Fletchery queue from Python, and Python against PowerShell on the same files. Temporary folders only: this
machine's own queue is never looked at."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import machine_queue as mq  # noqa: E402

NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class QueueCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FLETCHERY_QUEUE_", "LS_"))}
        env["ProgramData"] = str(self.root / "ProgramData")
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.paths = mq.beside(self.root / "q" / "heavy.json", "test")
        self.paths.folder.mkdir()

    def configure(self, text: str) -> Path:
        path = mq.config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def put(self, **fields) -> dict:
        record = {"schemaVersion": 1, "owner": "local", "runId": "local", "attempt": "0", "token": "t", "pid": os.getpid(),
                  "processStartUtc": mq.process_started(os.getpid()).isoformat(), "purpose": "a build",
                  "workspaces": [str(self.root / "work")], **fields}
        self.paths.lease.write_text(json.dumps(record), encoding="utf-8")
        return record


@unittest.skipUnless(os.name == "nt", "the settings file is a Windows machine's")
class Where(QueueCase):
    def test_nobody_set_it_up(self):
        with self.assertRaisesRegex(mq.QueueError, "setup -Folder"):
            mq.resolve()
        self.assertFalse((self.root / "ProgramData").exists())

    def test_order(self):
        a, b, c = (self.root / n for n in "abc")
        self.configure(json.dumps({"schemaVersion": 1, "folder": str(a)}))
        self.assertEqual(mq.resolve().folder, a)
        os.environ["LS_HEAVY_LEASE"] = str(b / "heavy.json")
        self.assertEqual(mq.resolve().folder, b)
        os.environ["FLETCHERY_QUEUE_LEASE"] = str(c / "heavy.json")
        with self.assertRaisesRegex(mq.QueueError, "different places"):
            mq.resolve()

    def test_a_setting_that_names_another_folder_than_the_machine(self):
        self.configure(json.dumps({"folder": str(self.root / "a")}))
        with self.assertRaisesRegex(mq.QueueError, "make them the same"):
            mq.resolve(str(self.root / "b" / "heavy.json"), "the worker's config")
        self.assertEqual(mq.resolve(str(self.root / "a" / "heavy.json")).folder, self.root / "a")

    def test_a_broken_settings_file(self):
        for text in ("{", "[]", '{"folder": "queue"}', '{"other": 1}'):
            self.configure(text)
            with self.assertRaises(mq.QueueError, msg=text):
                mq.resolve()

    def test_powershell_and_python_find_the_same_place(self):
        self.configure(json.dumps({"schemaVersion": 1, "folder": str(self.root / "a")}))
        self.assertEqual(json.loads(cli("status", "-Json").stdout)["folder"], str(mq.resolve().folder))


class Holding(QueueCase):
    def test_take_and_release(self):
        hold = mq.take(self.paths, "nightly", project="Harbor", workspaces=[self.root / "w"])
        self.assertTrue(hold)
        record = mq.read_hold(self.paths)
        self.assertEqual((record["owner"], record["project"], record["pid"]), ("local", "Harbor", os.getpid()))
        self.assertTrue(mq.alive(record))
        self.assertEqual(mq.holder(record), "nightly for Harbor")
        self.assertEqual(hold.environment()["LS_LANE_HOLD"], hold.environment()["FLETCHERY_QUEUE_HOLD"])
        late = mq.take(self.paths, "late", workspaces=[self.root / "w"])
        self.assertFalse(late)
        self.assertEqual(late.why, "nightly for Harbor")
        self.assertEqual(mq.tickets(self.paths), [])
        self.assertTrue(hold.release())
        self.assertIsNone(mq.read_hold(self.paths))
        self.assertFalse(hold.release())

    def test_someone_elses_hold_is_never_released(self):
        hold = mq.take(self.paths, "x", workspaces=[self.root / "w"])
        self.put(token="someone else")
        self.assertFalse(hold.release())
        self.assertTrue(self.paths.lease.exists())

    def test_an_unreadable_hold_keeps_the_pc(self):
        self.paths.lease.write_text('{"owner', encoding="utf-8")
        with self.assertRaises(mq.QueueError):
            mq.read_hold(self.paths)
        self.assertIn("cannot be used", mq.take(self.paths, "x", workspaces=[self.root]).why)
        self.assertTrue(self.paths.lease.exists())

    def test_alive(self):
        me = {"pid": os.getpid(), "processStartUtc": mq.process_started(os.getpid()).isoformat()}
        self.assertIs(mq.alive(me), True)
        me["processStartUtc"] = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
        self.assertIs(mq.alive(me), False)            # a recycled process ID
        self.assertIs(mq.alive({**me, "processStartUtc": "?"}), True)
        self.assertIsNone(mq.alive({"runId": "7"}))   # a CI run names no process

    def test_turns(self):
        first = mq.take(self.paths, "first", workspaces=[self.root])
        order, threads = [], []

        def run(name, rank):
            hold = mq.take(self.paths, name, workspaces=[self.root], rank=rank, wait=60, poll=0.05)
            order.append(name if hold else "refused")
            time.sleep(0.05)
            hold.release()
        for count, (name, rank) in enumerate((("second", 2), ("third", 2), ("build", 1)), 1):
            threads.append(threading.Thread(target=run, args=(name, rank)))
            threads[-1].start()
            end = time.time() + 20
            while len(mq.tickets(self.paths)) < count and time.time() < end:
                time.sleep(0.02)
        first.release()
        for thread in threads:
            thread.join(60)
        self.assertEqual(order, ["build", "second", "third"])

    def test_priority_work_goes_first(self):
        self.paths.priority.write_text(json.dumps({"why": "release 12", "pid": 1}), encoding="utf-8")
        self.assertEqual(mq.take(self.paths, "x", workspaces=[self.root]).why, "priority work (release 12)")
        mine = mq.take(self.paths, "x", workspaces=[self.root], rank=mq.RANK_PRIORITY)
        self.assertTrue(mine)
        mine.release()
        old = time.time() - 240
        os.utime(self.paths.priority, (old, old))
        self.assertEqual(mq.priority(self.paths), "")

    def test_the_marker(self):
        mq.set_priority(self.paths, True, "round 3", "NODE-01")
        self.assertIn("round 3", mq.priority(self.paths))
        self.assertEqual(mq.priority(self.paths, ignore_pid=os.getpid()), "")
        mq.set_priority(self.paths, False)
        self.assertFalse(self.paths.priority.exists())

    def test_a_waiting_run_hears_its_place_and_a_dead_one_loses_it(self):
        self.put()
        gone = mq.new_ticket(self.paths, "map bake")
        time.sleep(0.05)            # two tickets of one clock tick have no order
        ahead = mq.new_ticket(self.paths, "nightly build")
        time.sleep(0.05)            # and take() writes one more
        heard = []

        def waiting(who, line):
            heard.append((who, line))
            if len(heard) == 1:         # its program died: nobody keeps this one fresh
                old = time.time() - mq.FRESH_SECONDS - 60
                os.utime(gone, (old, old))
            elif len(heard) == 2:
                ahead.unlink()
        looks = iter([False, False, False, True])
        self.assertFalse(mq.take(self.paths, "x", workspaces=[self.root], wait=60, poll=0.01, waiting=waiting, stop=lambda: next(looks)))
        self.assertEqual(heard, [("a build", ["map bake", "nightly build"]), ("a build", ["nightly build"]), ("a build", [])])

    def test_what_a_waiting_run_says_and_how_often(self):
        said, at = [], [0.0]
        tell = mq.teller(said.append, 480, clock=lambda: at[0])
        for seconds, line in ((0, ["a", "b", "c", "d"]), (10, ["a", "b", "c", "d"]), (20, ["a"]), (300, ["a"]), (321, ["a"]), (330, [])):
            at[0] = float(seconds)
            tell("the nightly", line)
        self.assertEqual(said, [
            "Queued in the Fletchery queue for up to 480 min: the machine is in use by the nightly. Place 5 in line, after: a; b; c; and 1 more.",
            "Queued in the Fletchery queue for up to 480 min: the machine is in use by the nightly. Place 2 in line, after: a.",
            "Still queued after 5 of up to 480 min: the machine is in use by the nightly. Place 2 in line, after: a.",
            "Queued in the Fletchery queue for up to 480 min: the machine is in use by the nightly. First in line."])

    def test_a_caller_can_stop_waiting(self):
        self.put()
        hold = mq.take(self.paths, "x", workspaces=[self.root], wait=60, poll=0.01, stop=lambda: True)
        self.assertFalse(hold)


def cli(*args, **kwargs):
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                           str(HERE / "fletchery-queue.ps1"), *args], capture_output=True, text=True, timeout=120,
                          stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, **kwargs)


@unittest.skipUnless(os.name == "nt", "Windows PowerShell")
class WithPowerShell(QueueCase):
    """Two programs, one lock: each side must see, respect and outwait the other's hold."""

    def folder(self):
        return ("-Folder", str(self.paths.folder))

    def test_powershell_sees_and_respects_a_python_hold(self):
        hold = mq.take(self.paths, "python work", project="Quarry", workspaces=[self.root / "w"])
        status = json.loads(cli("status", "-Json", *self.folder()).stdout)
        self.assertEqual((status["free"], status["project"], status["holderAlive"]), (False, "Quarry", True))
        done = cli("run", *self.folder(), "-Purpose", "late", "-WaitMinutes", "0", "-WorkingDirectory", str(self.root),
                   "-Executable", "cmd.exe", "-Arguments", "/c exit 0")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(cli("release", *self.folder(), "-Token", "wrong").returncode, 1)
        # A step the holder starts is part of its turn.
        done = cli("run", *self.folder(), "-Purpose", "step", "-WaitMinutes", "0", "-WorkingDirectory", str(self.root),
                   "-Executable", "cmd.exe", "-Arguments", "/c exit 5", env={**os.environ, **hold.environment()})
        self.assertEqual(done.returncode, 5, done.stdout + done.stderr)
        self.assertTrue(hold.release())

    def test_python_waits_for_a_powershell_run_and_goes_next(self):
        run = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                str(HERE / "fletchery-queue.ps1"), "run", *self.folder(), "-Purpose", "ps work",
                                "-WorkingDirectory", str(self.root), "-Executable", "powershell.exe",
                                "-Arguments", "-NoProfile -Command Start-Sleep 4"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=NO_WINDOW)
        self.addCleanup(run.wait, 60)
        end = time.time() + 60
        while not self.paths.lease.exists() and time.time() < end:
            time.sleep(0.05)
        self.assertIs(mq.alive(mq.read_hold(self.paths)), True)
        self.assertEqual(mq.take(self.paths, "x", workspaces=[self.root / "w"]).why, "ps work")
        heard = []
        hold = mq.take(self.paths, "x", workspaces=[self.root / "w"], wait=60, poll=0.1, waiting=lambda who, ahead: heard.append(who))
        self.assertTrue(hold)
        self.assertIn("ps work", heard)
        hold.release()

    def test_a_crashed_powershell_run_is_cleared(self):
        dead = subprocess.Popen(["cmd.exe", "/c", "exit"], creationflags=NO_WINDOW)
        dead.wait()
        self.put(pid=dead.pid, processStartUtc="2020-01-01T00:00:00.0000000Z", purpose="crashed")
        said = mq.reclaim(self.paths)
        if "Cannot inspect" in said:                   # another account's Unreal runs here now: the hold rightly stays
            self.assertTrue(self.paths.lease.exists())
            self.skipTest(said)
        self.assertIn("Reclaimed", said)
        self.assertFalse(self.paths.lease.exists())

    def test_a_killed_run_is_cleared_whoever_else_names_its_folder(self):
        work = self.root / "work"
        work.mkdir()
        other = subprocess.Popen(["powershell", "-NoProfile", "-Command", f"Start-Sleep 300; '{work}\\x'"],
                                 creationflags=NO_WINDOW)
        self.addCleanup(other.wait, 60)
        self.addCleanup(other.kill)
        run = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                str(HERE / "fletchery-queue.ps1"), "run", *self.folder(), "-Purpose", "killed",
                                "-WorkingDirectory", str(work), "-Executable", "powershell.exe",
                                "-Arguments", "-NoProfile -Command Start-Sleep 300"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=NO_WINDOW)
        self.addCleanup(run.wait, 60)
        self.addCleanup(run.kill)
        end = time.time() + 60
        while not self.paths.lease.exists() and time.time() < end:
            time.sleep(0.05)
        record = mq.read_hold(self.paths)
        self.assertRegex(record["bound"], r"^Global\\FletcheryQueue-[0-9a-f]{32}$")
        self.assertEqual(mq.reclaim(self.paths), "Nothing to clear.")
        run.kill()
        run.wait()
        hold = mq.take(self.paths, "next", workspaces=[work], wait=60, poll=0.1)
        self.assertTrue(hold, hold.why)
        self.assertNotIn("bound", mq.read_hold(self.paths))      # Python's work is not in a job object
        hold.release()
        # The same dead hold without the field: the strict rule keeps it.
        self.put(**{k: v for k, v in record.items() if k != "bound"})
        self.assertRegex(mq.reclaim(self.paths), "hold retained")
        self.assertTrue(self.paths.lease.exists())


class FastCores(unittest.TestCase):
    def test_only_a_cpu_with_two_kinds_is_limited(self):
        mixed = [(1, 0b11 << (2 * i)) for i in range(8)] + [(0, 1 << i) for i in range(16, 20)]
        self.assertEqual(mq.fast_cores(mixed, 20), 0xFFFF)
        self.assertEqual(mq.fast_cores([(0, 1 << i) for i in range(8)], 8), 0)
        self.assertEqual(mq.fast_cores([], 8), 0)

    def test_this_machine(self):
        seen = 0
        for _, mask in mq.core_layout():
            self.assertEqual(seen & mask, 0)
            seen |= mask
        self.assertIn(seen, (0, 2 ** (os.cpu_count() or 1) - 1))


if __name__ == "__main__":
    unittest.main()

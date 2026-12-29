"""Checks sent to any free machine (submit.py): what a machine's settings may say, what both sides refuse, jobs that wait
for others, who gets a job, who may send one, what the page shows, and the whole way with two real workers."""
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["ProgramData"] = tempfile.mkdtemp(prefix="fletchery-test-")   # never this machine's own queue setting
for _name in [n for n in os.environ if n.startswith(("FLETCHERY_", "LS_"))]:
    del os.environ[_name]
sys.path.insert(0, str(Path(__file__).parent))
import app  # noqa: E402
import builds  # noqa: E402
import machines  # noqa: E402
import node_worker  # noqa: E402
import portal  # noqa: E402
import submit  # noqa: E402
import work  # noqa: E402
from config import Config  # noqa: E402

SHA = "a" * 40
HERE = Path(__file__).resolve().parent
TESTS = {"project": "Harbor", "kind": "Tests", "check": True, "heavy": False, "only": True, "parts": True, "repo": "example/harbor", "minutes": 30}
LINT = {**TESTS, "kind": "Lint", "only": False, "parts": False}
GOOD = ("a", "suite one", "tests/test_a.py::TestB::test_c", "a;b", "Suite.Case-2", "x" * 120)
BAD = ("-x", "/x", " x", "x ", "a..b", "a&b", "a|b", "a>b", "a^b", "%PATH%", 'a"b', "a'b", "a!b", "$(x)", "a`b", "a\nb", "a\n", "a,b", "a=b", "(a)", "x" * 121,
       "\u00e9", "\uff06", "{out}")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.m = machines.Machines(self.root / "state", "example/other")

    def node(self, name="NODE-01", can=(TESTS, LINT), **stats):
        key = self.m.add_machine(name)
        self.m.seen(name, "100.64.0.20", [], 16, "14", stats, list(can))
        return key

    def send(self, submitter="", hide=None, **over):
        out = self.m.submit({"project": "Harbor", "kind": "Tests", "sha": SHA, **over}, submitter or "this PC", submitter, hide)
        return [j["id"] for j in out["jobs"]]

    def end(self, job, code=0, machine="NODE-01"):
        got = self.m.claim(machine)
        self.assertEqual(got["id"], job)
        self.m.finish(machine, job, code, run=got["run"])

    def state(self, job):
        return self.m.job(job)["state"]

    def older(self, job, seconds):
        with self.m._db() as db:
            db.execute("UPDATE jobs SET created=? WHERE id=?", ((datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(), job))


class SettingsTests(unittest.TestCase):
    """A machine's own settings for a check, and what it refuses."""
    def setUp(self):
        self.kind = {"name": "Tests", "check": True, "commands": [["npm", "ci"], ["python", "tests/run_all.py", "--part", "{part}/{parts}", "--only={only}"]]}
        self.cfg = {"machine": "NODE-01", "workRoot": "D:/work", "repoUrl": "https://github.com/example/other.git",
                    "projects": [{"name": "Harbor", "repoUrl": "https://github.com/example/Harbor.git", "kinds": [self.kind]}]}

    def wrong(self, **kind):
        with patch.dict(self.kind, kind):
            made, said = node_worker.read_projects(self.cfg)
        self.assertEqual(made, {}, kind)
        return said[0]

    def job(self, recipe="machine-check", **params):
        return {"id": 1, "recipe": recipe, "repo": "example/harbor", "sha": SHA, "params": {"project": "Harbor", "kind": "Tests", **params}}

    def steps(self, **params):
        return [argv[1:] for _, argv in node_worker.build_steps(node_worker.plan_build(self.cfg, self.job(**params)), Path("ws"), None, SHA)]

    def test_says_what_it_checks_and_never_how(self):
        self.assertEqual(node_worker.can_build(self.cfg), [{"project": "Harbor", "kind": "Tests", "heavy": False, "tests": False, "check": True, "only": True,
                                                            "parts": True, "repo": "example/harbor", "minutes": 120.0}])
        self.assertEqual(machines.clean_builds(node_worker.can_build(self.cfg)), node_worker.can_build(self.cfg))
        self.kind.update(heavy=True, commands=[["x"]], timeoutMinutes=10)
        got = node_worker.can_build(self.cfg)[0]
        self.assertEqual((got["heavy"], got["only"], got["parts"], got["minutes"]), (True, False, False, 10.0))

    def test_a_wrong_check_is_named_and_not_offered(self):
        self.assertIn("takes no `output`", self.wrong(output=["dist"]))
        self.assertIn("takes no `testCommands`", self.wrong(testCommands=[["x"]]))
        self.assertIn("unknown placeholder {out}", self.wrong(commands=[["x", "{out}"]]))
        self.assertIn("unknown placeholder {version}", self.wrong(commands=[["x", "{version}"]]))
        self.assertIn("together", self.wrong(commands=[["x", "{part}"]]))
        self.assertIn("can only use {engine}", self.wrong(commands=[["{only}"]]))
        self.assertIn("`env`", self.wrong(env={"A": "{only}"}))
        self.assertIn("true or false", self.wrong(check="yes"))
        self.assertIn("unknown placeholder {only}", self.wrong(check=False, commands=[["x", "{out}", "{only}"]]))

    def test_a_filter_never_lands_in_code(self):
        for c in (["powershell", "-Command", "./t.ps1 {only}"], ["powershell", "./t.ps1", "{only}"], ["C:/x/pwsh.exe", "-NoProfile", "-c", "t", "{only}"],
                  ["bash", "-lc", "run {only}"], ["sh", "-c", "{only}"], ["python", "-c", "{only}"], ["node", "-e", "f('{only}')"],
                  ["cmd", "/c", "{only}"], ["cmd.exe", "/d", "/c", "x {only}"]):
            self.assertIn("run as code", self.wrong(commands=[c]), c)
        for c in (["powershell", "-NoProfile", "-File", "t.ps1", "-Only", "{only}"], ["bash", "t.sh", "{only}"], ["python", "-m", "tox", "-e", "{only}"],
                  ["bash", "-c", "t \"$1\"", "_", "{only}"], ["cmd", "/c", "t.bat", "{only}"], ["pytest", "-k", "{only}"], ["npm", "test", "--", "{only}"]):
            self.kind["commands"] = [c]
            self.assertEqual(node_worker.read_projects(self.cfg)[1], [], c)

    def test_fills_in_the_values(self):
        self.assertEqual(self.steps(only="a b", part="2", parts="3"), [["ci"], ["tests/run_all.py", "--part", "2/3", "--only=a b"]])
        self.assertEqual(self.steps(), [["ci"], ["tests/run_all.py", "--part", "1/1"]], "without a filter its whole argument is left out")

    def test_refuses_what_is_no_plain_value_or_not_taken(self):
        for only in BAD:
            with self.assertRaisesRegex(ValueError, "not plain text", msg=only):
                self.steps(only=only)
        for part, parts in (("0", "2"), ("3", "2"), ("1", ""), ("", "2"), ("x", "2"), ("1", "100"), ("\u0661", "2"), ("1\n", "2")):
            with self.assertRaisesRegex(ValueError, "part", msg=(part, parts)):
                self.steps(part=part, parts=parts)
        for extra in ({"version": "1.0"}, {"command": "calc"}, {"only": ["a"]}, {"part": 1, "parts": 2}):
            with self.assertRaisesRegex(ValueError, "does not take", msg=extra):
                self.steps(**extra)
        with self.assertRaisesRegex(ValueError, "is a check, not a build"):
            node_worker.plan_build(self.cfg, self.job("build"))
        self.kind["commands"] = [["x"]]
        with self.assertRaisesRegex(ValueError, "takes no filter"):
            self.steps(only="a")
        with self.assertRaisesRegex(ValueError, "cannot be split"):
            self.steps(part="1", parts="2")
        self.kind.update(check=False, output=["dist"])
        with self.assertRaisesRegex(ValueError, "is a build, not a check"):
            self.steps()

    def test_both_sides_agree_on_filters(self):
        for only in GOOD:
            self.assertEqual(machines.check_params("machine-check", {"project": "Harbor", "kind": "Tests", "only": only})["only"], only)
            self.assertEqual(self.steps(only=only)[1][-1], "--only=" + only)
        for only in BAD:
            if only.strip() == only:        # the sender's own spaces and line ends are cut off first
                with self.assertRaises(ValueError, msg=only):
                    machines.check_params("machine-check", {"project": "Harbor", "kind": "Tests", "only": only})

    @unittest.skipUnless(os.name == "nt", "cmd.exe reads the arguments of a .cmd program again")
    def test_a_cmd_program_gets_the_filter_as_it_was_sent(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            (Path(d) / "show.py").write_text("import json, sys; print(json.dumps(sys.argv[1:]))")
            (Path(d) / "run.cmd").write_text(f'@"{sys.executable}" "%~dp0show.py" %*\n')     # as npm.cmd passes them on
            for only in GOOD:
                out = subprocess.run([str(Path(d) / "run.cmd"), only, f"--only={only}"], capture_output=True, text=True, timeout=60)
                self.assertEqual(json.loads(out.stdout), [only, f"--only={only}"])


class SubmitTests(Base):
    def test_one_job_for_each_part(self):
        self.node()
        ids = self.send(project="harbor", kind="TESTS", parts=2, only="a b", ref="main")
        a, b = map(self.m.job, ids)
        self.assertEqual((a["recipe"], a["repo"], a["requested_by"], a["ref"]), ("machine-check", "example/harbor", "submit from this PC", "main"))
        self.assertEqual([a["params"], b["params"]], [{"project": "Harbor", "kind": "Tests", "only": "a b", "part": str(i), "parts": "2"} for i in (1, 2)])
        got = self.m.claim("NODE-01")
        self.assertEqual((got["id"], got["timeout_minutes"], got["round"]), (ids[0], 30, False))

    def test_refused_before_anything_is_queued(self):
        self.node(can=(TESTS, LINT, {"project": "Harbor", "kind": "Installer"}))
        self.node("NODE-02", can=(LINT,))
        for over, why in (({"kind": "Nope"}, "exist .*Harbor Lint, Harbor Tests"), ({"project": "Nope"}, "exist"), ({"kind": "Installer"}, "is a build"),
                          ({"kind": "Lint", "only": "a"}, "takes no filter"), ({"kind": "Lint", "parts": 2}, "cannot be split"), ({"only": "a&b"}, "filter"),
                          ({"machine": "NODE-02"}, "NODE-02 cannot .*NODE-01 can"), ({"machine": "NODE-09"}, "cannot"), ({"repo": "example/else"}, "is from example/else"),
                          ({"repo": "x"}, "owner/name"), ({"sha": "main"}, "40-character"), ({"sha": SHA + "\n;"}, "40-character"), ({"parts": 0}, "parts"),
                          ({"parts": 51}, "parts"), ({"parts": "2"}, "parts"), ({"parts": True}, "parts"), ({"only": ["a"]}, "texts"), ({"after": [99]}, "No job 99"),
                          ({"after": "1"}, "job numbers"), ({"after": [True]}, "job numbers"), ({"after": [2 ** 70]}, "job numbers")):
            with self.assertRaisesRegex(ValueError, why, msg=over):
                self.send(**over)
        self.assertEqual(self.m.view()["jobs"], [])

    def test_no_machine_offers_a_check(self):
        self.node(can=())
        with self.assertRaisesRegex(ValueError, 'No machine offers a check yet'):
            self.send()

    def test_a_hidden_project_is_not_named(self):
        self.node(can=(LINT, {**TESTS, "project": "Lantern", "repo": "example/lantern"}))
        with self.assertRaises(ValueError) as e:
            self.send(hide=lambda project, repo: repo == "example/lantern")
        self.assertNotIn("Lantern", str(e.exception))

    def test_busy_or_away_is_queued_and_said(self):
        self.node()
        self.m.set_off("NODE-01", True)
        out = self.m.submit({"project": "Harbor", "kind": "Tests", "sha": SHA}, "this PC")
        self.assertEqual(out["waits"], "no machine is free now: NODE-01 is turned off")
        self.m.set_off("NODE-01", False)
        self.assertIn("NODE-01 is free", self.m.follow(1)["waits"])
        with self.m._db() as db:
            db.execute("UPDATE machines SET last_seen='2000-01-01T00:00:00+00:00'")
        self.assertIn("away or not connected", self.m.follow(1)["waits"])

    def test_only_a_machine_that_offers_the_check_gets_it(self):
        self.node("Old", can=({"project": "Harbor", "kind": "Tests"},))            # a worker from before checks: it says it builds that
        self.node("Fork", can=({**TESTS, "repo": "example/fork"},))
        self.node("Plain", can=({**TESTS, "parts": False},))
        self.node()
        self.send(repo="example/harbor", parts=2)
        for name in ("Old", "Fork", "Plain"):
            self.assertIsNone(self.m.claim(name), name)
        self.assertIsNotNone(self.m.claim("NODE-01"))
        build = self.m.enqueue("build", SHA, {"project": "Harbor", "kind": "Tests"}, repo="example/harbor")
        self.assertIsNone(self.m.claim("Fork"), "a build never goes to a check")
        self.assertEqual(self.m.claim("Old")["id"], build)

    def test_one_named_machine(self):
        self.node()
        self.node("NODE-02")
        job, = self.send(machine="node-02")
        self.assertIsNone(self.m.claim("NODE-01"))
        self.assertEqual([n for n, _ in app.job_waits_for(self.m.job(job), self.m.view()["machines"])], ["NODE-02"])
        self.end(job, 1, "NODE-02")
        again = self.m.retry(job)
        self.assertIsNone(self.m.claim("NODE-01"))
        self.end(again, 0, "NODE-02")

    def test_a_check_never_goes_ahead_of_a_build(self):
        self.node(can=(TESTS, {"project": "Harbor", "kind": "Installer"}))
        check, = self.send(submitter="round-1")
        again = self.m.enqueue("checkout-only", SHA, {})
        build = self.m.enqueue("build", SHA, {"project": "Harbor", "kind": "Installer"}, requested_by="build Harbor", repo="example/harbor")
        round_ = self.m.enqueue("checkout-only", SHA, {}, requested_by="round 4")
        for job in (round_, build, check, again):
            self.end(job)

    def test_a_check_that_is_not_safe_twice(self):
        self.node(can=({**TESTS, "repeat": False},))
        job, = self.send()
        self.m.claim("NODE-01")
        self.m.reap(datetime.now(timezone.utc) + timedelta(minutes=10))
        self.assertEqual(self.state(job), "lost")

    def test_over_its_time_is_timed_out_not_cancelled(self):
        self.node()
        job, = self.send()
        run = self.m.claim("NODE-01")["run"]
        t = datetime.now(timezone.utc) + timedelta(minutes=41)
        self.m.reap(t, since=t.isoformat())
        self.assertTrue(self.m.heartbeat("NODE-01", job, run=run)["cancel"])
        self.m.finish("NODE-01", job, 130, "Cancelled from Fletchery", run=run)
        got = self.m.follow(job)["job"]
        self.assertEqual((got["state"], got["exit_code"], got["summary"], submit.code_of(got)), ("failed", 124, "Timed out", 124))


class AfterTests(Base):
    def setUp(self):
        super().setUp()
        self.node()

    def test_waits_until_all_have_passed(self):
        a, = self.send()
        b, = self.send()
        c, = self.send(after=[a, b])
        self.assertEqual(self.m.follow(c)["waits"], f"waits for job {a}, {b}")
        self.end(a)
        self.end(b)
        self.end(c)
        self.end(self.send(after=[a, c])[0])        # ended already, and passed

    def test_ends_with_the_job_it_waited_for_and_so_do_those_behind_it(self):
        for code, how in ((1, "failed"), (None, "was cancelled")):
            a, = self.send()
            b, = self.send(after=[a])
            c, = self.send(after=[b])
            self.end(a, code) if code else self.m.cancel(a)
            self.assertEqual((self.state(b), self.m.job(b)["summary"]), ("cancelled", f"Not started: job {a}, which it waited for, {how}"))
            self.assertIn(f"job {b}, which", self.m.job(c)["summary"])
            with self.assertRaisesRegex(ValueError, f"Job {a} {how}"):
                self.send(after=[a])
        self.assertIsNone(self.m.claim("NODE-01"))

    def test_a_lost_job_that_runs_again_is_still_waited_for(self):
        a, = self.send()
        b, = self.send(after=[a])
        later = datetime.now(timezone.utc) + timedelta(minutes=10)
        self.m.claim("NODE-01")
        self.m.reap(later)
        self.assertEqual((self.state(a), self.state(b)), ("queued", "queued"))
        self.assertEqual(self.m.claim("NODE-01")["id"], a)
        self.m.reap(later)
        self.assertEqual((self.state(a), self.state(b)), ("lost", "cancelled"))
        self.assertIn("was lost", self.m.job(b)["summary"])

    def test_run_again_waits_for_the_newest_run_of_the_one_before(self):
        a, = self.send()
        b, = self.send(after=[a])
        self.end(a, 1)
        with self.assertRaisesRegex(ValueError, f"Job {a} failed"):
            self.m.retry(b)
        a2 = self.m.retry(a)
        self.end(a2, 1)
        a3 = self.m.retry(a2)
        b2 = self.m.retry(b)
        self.assertEqual(self.m.job(b2)["after"], [a3])
        self.assertEqual(self.state(b), "cancelled", "the first one has ended for good")
        self.end(a3)
        self.end(b2)

    def test_a_revoked_machine_ends_what_waits_for_its_stopped_job(self):
        a, = self.send()
        b, = self.send(after=[a])
        self.m.claim("NODE-01")
        self.m.cancel(a)
        self.m.revoke("NODE-01")
        self.assertEqual((self.state(a), self.state(b)), ("cancelled", "cancelled"))


class FairTests(Base):
    """Machines ask by themselves: one whose processor is full leaves the job to a calmer one, for a minute."""
    def test_a_full_machine_lets_a_calm_one_go_first(self):
        self.node(cpu_percent=99)
        self.node("NODE-02", cpu_percent=6)
        job, = self.send()
        self.assertIsNone(self.m.claim("NODE-01"))
        self.assertEqual(self.m.claim("NODE-02")["id"], job)
        second, = self.send()
        self.assertEqual(self.m.claim("NODE-01")["id"], second, "the calm one is busy now, so nothing is gained by waiting")

    def test_not_for_longer_than_a_minute(self):
        self.node(cpu_percent=99)
        self.node("NODE-02", cpu_percent=6)
        job, = self.send()
        self.older(job, 61)
        self.assertEqual(self.m.claim("NODE-01")["id"], job)

    def test_the_minute_starts_when_the_job_can_start(self):
        self.node(cpu_percent=6)
        a, = self.send()
        b, = self.send(after=[a])
        self.older(b, 3600)
        self.end(a)
        self.m.seen("NODE-01", stats={"cpu_percent": 99})
        self.node("NODE-02", cpu_percent=6)
        self.assertIsNone(self.m.claim("NODE-01"))
        self.assertEqual(self.m.claim("NODE-02")["id"], b)

    def test_never_when_no_calmer_one_could_take_it(self):
        def others(name, **stats):
            self.m = machines.Machines(self.root / name, "example/other")
            self.node(cpu_percent=99)
            if stats:
                self.node("NODE-02", **{"can": (TESTS,), **stats})
        for name, stats in (("alone", {}), ("other", {"can": (LINT,), "cpu_percent": 5}), ("full", {"cpu_percent": 90}), ("unknown", {"paused": False}),
                            ("paused", {"cpu_percent": 5, "paused": True, "pause_file": True}), ("battery", {"cpu_percent": 5, "on_battery": True, "battery_ok": False})):
            others(name, **stats)
            self.assertIsNotNone(self.send() and self.m.claim("NODE-01"), name)
        others("pinned", cpu_percent=5)
        self.send(machine="NODE-01")
        self.assertIsNotNone(self.m.claim("NODE-01"))
        others("gone", cpu_percent=5)
        self.send()
        with self.m._db() as db:
            db.execute("UPDATE machines SET last_seen='2000-01-01T00:00:00+00:00' WHERE name='NODE-02'")
        self.assertIsNotNone(self.m.claim("NODE-01"))

    def test_a_light_check_does_not_mind_a_local_run_there(self):
        self.node(cpu_percent=99)
        self.node("NODE-02", cpu_percent=5, paused=True, lease_only=True)
        self.send()
        self.assertIsNone(self.m.claim("NODE-01"))
        self.assertIsNotNone(self.m.claim("NODE-02", rounds_only=True))

    def test_a_check_does_not_slip_ahead_of_a_build_that_was_left(self):
        installer = {"project": "Harbor", "kind": "Installer", "heavy": True}
        self.node(can=(TESTS, installer), cpu_percent=99)
        self.node("NODE-02", can=(installer,), cpu_percent=5)
        check, = self.send()
        build = self.m.enqueue("build", SHA, {"project": "Harbor", "kind": "Installer"}, requested_by="build Harbor", repo="example/harbor")
        self.assertIsNone(self.m.claim("NODE-01"))
        self.assertEqual(self.m.claim("NODE-02")["id"], build)
        self.assertEqual(self.m.claim("NODE-01")["id"], check)


class ApiTests(Base):
    """Another machine sends checks with its own key."""
    def setUp(self):
        super().setUp()
        self.keys = {n: self.node(n) for n in ("NODE-01", "NODE-02", "NODE-03")}
        self.said = []
        self.api = machines.WorkerApi(self.m, "127.0.0.1:0", log=self.said.append)
        self.m.submit_from = {"node-02", "node-03"}

    def call(self, what, machine="NODE-02", **body):
        return self.api.handle(f"/v1/jobs/{what}", machine, self.keys[machine], "100.64.0.20", body)

    def new(self, machine="NODE-02", **over):
        return self.call("submit", machine, **{"project": "Harbor", "kind": "Tests", "sha": SHA, **over})

    def test_off_unless_the_profile_names_the_machine(self):
        for what in ("submit", "read", "cancel"):
            code, out = self.call(what, "NODE-01", project="Harbor", kind="Tests", sha=SHA, id=1)
            self.assertEqual(code, 403)
            self.assertIn("submitFrom", out["error"])
        self.assertEqual(self.api.handle("/v1/jobs/submit", "NODE-02", "wrong", "ip", {})[0], 401)
        self.assertEqual(self.m.view()["jobs"], [])
        cfg = SimpleNamespace(state_dir=str(self.root / "c"), repo="o/r", machines={})
        self.assertEqual(machines.Coordinator(cfg, None, log=self.said.append).machines.submit_from, set())
        cfg.machines = {"submitFrom": "NODE-01"}
        self.assertEqual(machines.Coordinator(cfg, None, log=self.said.append).machines.submit_from, set())
        self.assertIn("submitFrom is a list", self.said[-1])
        cfg.machines = {"submitFrom": ["NODE-01"]}
        self.assertEqual(machines.Coordinator(cfg, None, log=self.said.append).machines.submit_from, {"node-01"})

    def test_only_checks_and_only_its_own(self):
        self.m.seen("NODE-01", builds=[TESTS, {"project": "Harbor", "kind": "Installer"}])
        self.assertEqual(self.new(kind="Installer")[0], 400)
        code, out = self.new()
        job = out["jobs"][0]["id"]
        self.assertEqual((code, self.m.job(job)["recipe"], self.m.job(job)["requested_by"]), (200, "machine-check", "submit from NODE-02"))
        mine, = self.send()
        for what in ("read", "cancel"):
            for machine, i in (("NODE-03", job), ("NODE-02", mine), ("NODE-02", 99), ("NODE-02", 0)):
                self.assertEqual(self.call(what, machine, id=i)[0], 404, (what, machine, i))
            self.assertEqual(self.call(what, id=2 ** 80)[0], 400)
            self.assertEqual(self.call(what, id="x")[0], 400)
        self.assertEqual(self.new(after=[mine])[1]["error"], f"No job {mine} to wait for")
        self.assertEqual((self.state(job), self.state(mine)), ("queued", "queued"))
        self.assertEqual(self.call("read", id=job)[1]["job"]["state"], "queued")
        self.assertEqual(self.call("cancel", id=job), (200, {"state": "cancelled"}))
        self.assertFalse([x for x in self.said for k in self.keys.values() if k in x])

    def test_at_most_fifty_unfinished_for_each(self):
        self.assertEqual(self.new(parts=49)[0], 200)
        code, out = self.new(parts=2)
        self.assertEqual((code, len(self.m.view(jobs=99)["jobs"])), (400, 49), "all of the parts or none")
        self.assertIn("49 unfinished", out["error"])
        self.assertEqual(self.new()[0], 200)
        self.assertEqual(self.new()[0], 400)
        self.assertEqual(self.new("NODE-03")[0], 200)
        self.m.cancel(1)
        self.assertEqual(self.new()[0], 200)

    def test_asking_does_not_make_a_machine_look_connected(self):
        with self.m._db() as db:
            db.execute("UPDATE machines SET last_seen='2000-01-01T00:00:00+00:00' WHERE name='NODE-02'")
        self.new()
        self.assertFalse(next(m for m in self.m.view()["machines"] if m["name"] == "NODE-02")["online"])

    def test_the_log_from_where_the_last_read_ended(self):
        job = self.new()[1]["jobs"][0]["id"]
        run = self.m.claim("NODE-01")["run"]
        text = "one\n" + "\u20ac" * 3000 + "\n"
        self.m.append_log("NODE-01", job, text, run)
        got, at = "", 0
        with patch.object(machines, "LOG_CHUNK", 1000):     # cuts characters in half
            while True:
                out = self.call("read", id=job, offset=at)[1]
                got, at = got + out["log"], out["next"]
                if not out["more"]:
                    break
        self.assertEqual((got, at), (text, len(text.encode())))
        self.assertEqual(self.call("read", id=job, offset=at)[1]["log"], "")
        self.assertEqual(self.call("read", id=job, offset=10 ** 9)[1]["next"], at)
        with open(self.m.logs / f"{job}.log", "ab") as f:
            f.write(b"\xe2\x82")
        self.assertEqual(self.call("read", id=job, offset=at)[1]["next"], at, "half a character waits for the rest")
        self.m.finish("NODE-01", job, 1, run=run)
        self.assertEqual(self.call("read", id=job, offset=at)[1]["next"], at + 2)

    def test_an_older_backend_drops_what_it_does_not_know(self):
        # A new worker beside an older Fletchery: that one sees a kind that builds, and the worker refuses such a build.
        self.assertEqual(set(TESTS) - {"project", "kind", "heavy", "check", "only", "parts", "repo", "minutes"}, set())
        self.assertNotIn("check", machines.clean_builds([{k: v for k, v in TESTS.items() if k in ("project", "kind", "heavy", "tests")}])[0])

    def test_a_database_from_before_is_brought_along(self):
        with self.m._db() as db:
            for col in ("after_ids", "pin", "submitter", "retry_of"):
                db.execute(f"ALTER TABLE jobs DROP COLUMN {col}")
            db.execute("INSERT INTO jobs(recipe, repo, sha, created) VALUES('checkout-only', 'o/r', ?, ?)", (SHA, machines.now()))
        self.m = machines.Machines(self.root / "state", "example/other")
        self.assertEqual(self.m.claim("NODE-01")["recipe"], "checkout-only")


class PageTests(Base):
    """What the window and the phone see, and the way in from this PC."""
    def setUp(self):
        super().setUp()
        self.node(can=(TESTS, LINT, {**TESTS, "project": "Lantern", "repo": "example/lantern"}))
        cfg = Config()
        cfg.name, cfg.repo, cfg.state_dir = "Other", "example/other", str(self.root / "app")
        self.app = app.App(cfg, log_print=lambda *a, **k: None)
        self.app.machines = SimpleNamespace(machines=self.m, error="")
        self.app.parking = SimpleNamespace(says=dict)
        self.page = portal.Portal(self.app.status, {"users": [], "live": None}, state_dir=self.root, desktop_port=1, actions=self.app.actions(),
                                  job_log=self.app.job_log, job_read=self.app.job_read)
        self.app.portal = self.page

    def act(self, what, **data):
        return self.page.actions[f"/api/jobs/{what}"]({"_from": "the window", **data})

    def test_submit_read_and_the_log_line(self):
        out = self.act("submit", project="Harbor", kind="Tests", sha=SHA)
        job = out["jobs"][0]["id"]
        self.assertIn(f"machines: this PC sent job {job}: Harbor Tests at {SHA[:10]}", [r["line"] for r in self.app.lines])
        code, got = self.page.read_job(f"id={job}&offset=0")
        self.assertEqual((code, got["job"]["state"], got["log"]), (200, "queued", ""))
        for query, want in (("id=99", 404), ("id=x", 400), ("", 404), ("id=1&offset=x", 400), ("id=" + "9" * 30, 400)):
            self.assertEqual(self.page.read_job(query)[0], want, query)

    def test_a_project_that_shows_only_a_summary(self):
        for words in ({"Lantern": "summary"}, {"example/lantern": "summary"}):
            self.page.privacy = portal.Privacy(words, None)
            self.assertTrue(self.page.off_limits("/api/jobs/submit", {"project": "Lantern", "kind": "Tests", "sha": SHA, "repo": "example/lantern"}))
            self.assertFalse(self.page.off_limits("/api/jobs/submit", {"project": "Harbor", "kind": "Tests", "sha": SHA, "repo": "example/harbor"}))
            for wanted in ({"project": "Nope"}, {"project": "Lantern"}):
                with self.assertRaises(ValueError) as e:
                    self.act("submit", kind="Tests", sha=SHA, **wanted)
                self.assertNotIn("Lantern", str(e.exception).split("exist")[-1])
            job, = self.send(project="Lantern", submitter="NODE-01")        # another machine of yours may still send it
            self.m.claim("NODE-01")
            text = json.dumps(self.page.summary())
            self.assertNotIn("antern", text)
            self.assertTrue(self.page.off_limits("/api/jobs/cancel", {"id": job}))
            got = self.page.read_job(f"id={job}")[1]
            self.assertNotIn("antern", json.dumps(got))
            self.assertEqual((got["job"]["state"], got["private"]), ("running", True))
            for _ in range(45):             # and also when the page lists it no longer
                self.send()
            self.m.finish("NODE-01", job, 1)
            self.assertTrue(self.page.off_limits("/api/jobs/cancel", {"id": job}))
            for j in self.m.view(jobs=60)["jobs"]:
                self.m.cancel(j["id"])

    def test_a_summary_project_that_may_be_built_from_here(self):
        self.app.cfg.builds = {"projects": [{"name": "Lantern", "repo": "example/lantern", "buildWhenPrivate": True, "kinds": [{"name": "Installer"}]}]}
        self.page.privacy = portal.Privacy({"Lantern": "summary", "example/lantern": "summary"}, None)
        data = {"project": "Lantern", "kind": "Tests", "sha": SHA, "repo": "example/lantern"}
        self.assertFalse(self.page.off_limits("/api/jobs/submit", data))
        self.assertTrue(self.page.off_limits("/api/jobs/submit", {**data, "only": "Lantern"}))
        job = self.act("submit", **data)["jobs"][0]["id"]
        self.assertEqual(self.page.read_job(f"id={job}")[1]["job"], {"id": job, "state": "queued", "exit_code": None, "machine": ""})

    def test_the_lists_say_what_it_is(self):
        first, second = self.send(parts=2)
        third, = self.send(after=[first])
        self.m.claim("NODE-01")
        titles = {x["title"]: x for x in self.app.machine_jobs()}
        self.assertIn(f"Fletchery check Harbor Tests, part 1 of 2 (job #{first})", titles)
        self.assertEqual(titles[f"Fletchery check Harbor Tests (job #{third})"]["detail"], f"job #{first} first")
        self.older(second, 3600)
        self.assertEqual(self.app.machine_blockers(), [], "a line of checks is no alert")
        self.m.finish("NODE-01", first, 1, "Check failed (exit 1)")
        rows, _, _ = work.build(work.collect(None, self.app.status()))
        row = next(r for r in rows if r["title"] == f"Harbor Tests, part 1 of 2 #{first}")
        self.assertEqual((row["project"], row["group"]), ("Harbor", "done"), "its sender has the exit code: no one else is asked to look")

    def test_builds_does_not_offer_a_check(self):
        game = {"name": "Harbor", "disabled": "", "release_file": ""}
        kind = {"name": "Tests", "disabled": "", "how": "machine", "labels": [], "ram": 0}
        self.assertIn("No machine is set up to build this", builds.Builds.plan(self.app.builds, game, kind, self.m.lines())["text"])


def git(folder, *args):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=you@example.com", "-c", "commit.gpgsign=false", *args], cwd=folder, check=True,
                          capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()


RUNNER = """import argparse, sys, time
ap = argparse.ArgumentParser()
ap.add_argument('--part'); ap.add_argument('--only', default='')
a = ap.parse_args()
if open('deps.txt').read() != 'installed':
    sys.exit(2)
print('part', a.part, 'only', repr(a.only))
if a.only == 'nothing':
    sys.exit(2)
if a.only == 'slow':
    time.sleep(120)
time.sleep(4 if not a.part.endswith('/1') else 0)
print(('FAIL' if a.only == 'broken' else 'PASS') + '  Suite ' + a.part + ' (1s)')
sys.exit(1 if a.only == 'broken' else 0)
"""


def make_repo(root: Path) -> Path:
    """A checkout with a remote at <root>/remote/example/harbor, one pushed commit on it."""
    bare, src = root / "remote" / "example" / "harbor", root / "src"
    (src / "tests").mkdir(parents=True)
    bare.mkdir(parents=True)
    git(bare, "init", "-q", "--bare")
    git(src, "init", "-q")
    git(src, "checkout", "-q", "-b", "main")
    (src / "tests" / "run_all.py").write_text(RUNNER)
    git(src, "add", ".")
    git(src, "commit", "-qm", "one")
    git(src, "remote", "add", "origin", str(bare))
    git(src, "push", "-q", "origin", "main")
    git(src, "fetch", "-q", "origin")
    return src


class CommitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.src = make_repo(Path(self.tmp.name).resolve())
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.src)

    def test_the_commit_that_was_pushed(self):
        head = git(self.src, "rev-parse", "HEAD")
        want = {"sha": head, "repo": "example/harbor", "ref": "main"}
        self.assertEqual(submit.commit(), want)
        self.assertEqual(submit.commit("main"), {**want, "ref": ""})
        self.assertEqual(submit.commit(head.upper())["sha"], head)
        self.assertEqual(submit.commit("b" * 40), {"sha": "b" * 40, "repo": "", "ref": ""})
        with self.assertRaisesRegex(submit.Refused, "no commit"):
            submit.commit("--all")

    def test_refuses_what_other_machines_cannot_have(self):
        (self.src / "new.txt").write_text("x")
        with self.assertRaisesRegex(submit.Refused, "not committed .*new.txt.*commit and push first"):
            submit.commit()
        self.assertEqual(submit.commit("HEAD")["repo"], "example/harbor", "a named commit does not ask about the files here")
        git(self.src, "add", ".")
        git(self.src, "commit", "-qm", "two")
        for given in ("", "HEAD", git(self.src, "rev-parse", "HEAD")):
            with self.assertRaisesRegex(submit.Refused, "no remote branch.*commit and push first"):
                submit.commit(given)
        git(self.src, "push", "-q", "origin", "main")
        self.assertEqual(submit.commit()["ref"], "main")

    def test_outside_a_checkout(self):
        with patch.object(submit, "git", return_value=None), self.assertRaisesRegex(submit.Refused, "not a git checkout"):
            submit.commit()


class Link:
    """Answers `read` from a list for each job; an exception in it is raised."""
    def __init__(self, **answers):
        self.answers = {int(k[1:]): list(v) for k, v in answers.items()}

    def call(self, what, body):
        rows = self.answers[body["id"]]
        got = rows.pop(0) if len(rows) > 1 else rows[0]
        if isinstance(got, BaseException):
            raise got
        state, log, code = got
        return {"job": {"id": body["id"], "state": state, "exit_code": code, "summary": ""}, "log": log, "next": 0, "more": False, "waits": ""}


class FollowTests(unittest.TestCase):
    def setUp(self):
        p = patch.object(submit, "POLL_SECONDS", 0)
        p.start()
        self.addCleanup(p.stop)

    def test_the_exit_code_is_the_worst(self):
        job = lambda state, code=None: {"id": 1, "state": state, "exit_code": code}     # noqa: E731
        order = [job("passed", 0), job("failed", 2), job("cancelled", 130), job("lost"), job("failed", 124), job("failed", 7)]
        self.assertEqual([submit.worst([j]) for j in order], [0, 2, 130, 98, 124, 1])
        for i, j in enumerate(order):
            self.assertEqual(submit.worst(list(reversed(order[:i + 1]))), submit.code_of(j))
        self.assertEqual(submit.worst([job("failed", 1), job("running")]), 3)

    def test_whole_lines_marked_with_their_job_through_a_restart(self):
        link = Link(j1=[("queued", "", None), submit.Away("x"), ("running", "a\nb", None), ("passed", "c\nend", 0)], j2=[("failed", "z\r\n", 1)])
        lines, notes = [], []
        jobs = submit.follow(link, [1, 2], lines.append, notes.append)
        self.assertEqual((submit.worst(jobs), sorted(lines)), (1, ["[1] a", "[1] bc", "[1] end", "[2] z"]))
        self.assertEqual(sum("trying again" in n for n in notes), 1)

    def test_no_answer_for_long_says_how_to_go_on(self):
        with patch.object(submit, "GIVE_UP_SECONDS", -1), self.assertRaisesRegex(submit.Refused, "may still run.*jobs status 1 --wait"):
            submit.follow(Link(j1=[submit.Away("x")]), [1], print, lambda t: None)

    def test_interrupted_leaves_the_jobs(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(submit.finish(Link(j4=[KeyboardInterrupt()]), [4, 5], False), 130)
        self.assertIn("The jobs go on", err.getvalue())
        self.assertIn("jobs status 4,5 --wait", err.getvalue())


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class EndToEndTests(Base):
    """The command, the backend's page and worker API, and two workers, each a process of its own, on this machine."""
    def setUp(self):
        super().setUp()
        self.src = make_repo(self.root)
        cfg = Config()
        cfg.name, cfg.repo, cfg.state_dir, cfg.machines = "Other", "example/other", str(self.root / "state"), {"submitFrom": ["NODE-02"]}
        self.app = app.App(cfg, log_print=lambda *a, **k: None)
        self.app.machines = machines.Coordinator(cfg, None, log=self.app.log)
        self.m = self.app.machines.machines
        self.app.parking = SimpleNamespace(says=dict)
        self.api = machines.WorkerApi(self.m, "127.0.0.1:0", log=self.app.log)
        real = self.api._dispatch
        self.api._dispatch = lambda path, *a: (lambda got: (got[0], {**got[1], "poll_seconds": 1}) if path == "/v1/hello" else got)(real(path, *a))
        self.api.start()
        self.addCleanup(self.api.stop)
        port = free_port()
        self.page = portal.Portal(self.app.status, {"users": [], "live": None}, state_dir=self.root, desktop_port=port, actions=self.app.actions(),
                                  job_log=self.app.job_log, job_read=self.app.job_read)
        self.app.portal = self.page
        self.page.start()
        self.addCleanup(self.page.stop)
        (self.root / "home").mkdir()
        self.env = {**os.environ, "USERPROFILE": str(self.root / "home"), "HOME": str(self.root / "home"), "PYTHONPATH": str(HERE.parent)}
        self.profile = self.root / "p.json"
        self.profile.write_text(json.dumps({"name": "Other", "workers": {"dashboardPort": port}}))
        self.workers = [self.worker(n) for n in ("NODE-01", "NODE-02")]
        until = time.monotonic() + 60
        while sum(m["online"] and bool(m["builds"]) for m in self.m.view()["machines"]) < 2:
            self.assertLess(time.monotonic(), until, "the workers did not sign in")
            time.sleep(0.2)

    def worker(self, name):
        (self.root / f"{name}.key").write_text(self.m.add_machine(name))
        config = self.root / f"{name}.json"
        install = "open('deps.txt', 'w').write('installed')"            # what `npm ci` does in a real one
        config.write_text(json.dumps({
            "coordinator": f"http://127.0.0.1:{self.api.server.server_address[1]}", "machine": name, "keyFile": str(self.root / f"{name}.key"),
            "workRoot": str(self.root / name), "repoUrl": "https://github.com/example/other.git", "heavyLeaseFile": "", "recipes": [], "workOnBattery": True,
            "projects": [{"name": "Harbor", "repoUrl": str(self.root / "remote" / "example" / "harbor"), "lfs": False, "kinds": [
                {"name": "Tests", "check": True, "minFreeGB": 0,
                 "commands": [[sys.executable, "-c", install], [sys.executable, "tests/run_all.py", "--part", "{part}/{parts}", "--only={only}"]]},
                {"name": "Quick", "check": True, "minFreeGB": 0, "timeoutMinutes": 0.1, "commands": [[sys.executable, "-c", install], [
                    sys.executable, "tests/run_all.py", "--part", "1/1", "--only={only}"]]},
                {"name": "Missing", "check": True, "minFreeGB": 0, "commands": [["no-such-program-here"]]}]}]}))
        p = subprocess.Popen([sys.executable, str(HERE / "node_worker.py"), "run", "--config", str(config)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, env=self.env)
        self.addCleanup(self.stop, p)
        return p

    @staticmethod
    def stop(p):
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        p.kill()
        p.wait(30)

    def cli(self, *args, via=()):
        out = subprocess.run([sys.executable, "-m", "fletchery", *args, *(via or ("--profile", str(self.profile)))], cwd=self.src, env=self.env,
                             capture_output=True, text=True, encoding="utf-8", timeout=180, stdin=subprocess.DEVNULL)
        return out.returncode, out.stdout, out.stderr

    TESTS = ("submit", "--project", "Harbor", "--kind", "Tests")

    def let_go_after(self, job_id):
        """Let the machines take work again once this job is in the line and its sender has had a moment to read where it stands."""
        def watch():
            until = time.monotonic() + 170
            while self.m.job(job_id) is None and time.monotonic() < until:
                time.sleep(0.1)
            time.sleep(1)
            self.m.set_held(False)
        t = threading.Thread(target=watch, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)

    # Each test has its own backend and workers, so they can run side by side (python -m pytest file::class::test).
    def test_parts_land_on_both_machines_and_a_failing_check_says_so(self):
        tests = self.TESTS
        with self.subTest("two parts land on both machines"):
            code, out, err = self.cli(*tests, "--parts", "2", "--wait")
            self.assertEqual(code, 0, out + err)
            self.assertIn("[1] part 1/2 only ''", out)
            self.assertIn("[2] part 2/2 only ''", out)
            jobs = [self.m.job(i) for i in (1, 2)]
            self.assertEqual({j["machine"] for j in jobs}, {"NODE-01", "NODE-02"})
            self.assertEqual([j["summary"] for j in jobs], ["Passed", "Passed"])
            self.assertEqual([c["name"] for s in self.m.job_steps(1)["steps"] for c in s["checks"]], ["Suite 1/2"], "the PASS and FAIL marks are kept")
            self.assertFalse([d for n in ("NODE-01", "NODE-02") for d in (self.root / n).rglob("builds")], "a check leaves no output folder")
        with self.subTest("a failing check gives 1 and its log"):
            code, out, err = self.cli(*tests, "--only", "broken", "--wait", "--json")
            self.assertEqual(code, 1, out + err)
            self.assertIn("FAIL  Suite 1/1 (1s)", err)
            got = json.loads(out)
            self.assertEqual((got["exit"], got["jobs"][0]["state"], got["jobs"][0]["summary"]), (1, "failed", "Check 2 of 2 failed (exit 1)"))

    def test_a_job_waits_for_others(self):
        tests = self.TESTS
        with self.subTest("after"):
            failed = json.loads(self.cli(*tests, "--only", "broken", "--wait", "--json")[1])["jobs"][0]["id"]
            code, out, err = self.cli(*tests, "--after", str(failed))
            self.assertEqual((code, out), (2, ""))
            self.assertIn(f"Job {failed} failed", err)
            self.m.set_held(True)           # no job may end before the one that waits for it is in the line, however slow this PC is
            first = json.loads(self.cli(*tests, "--parts", "2", "--json")[1])["jobs"]
            ids = ",".join(str(j["id"]) for j in first)
            self.let_go_after(first[-1]["id"] + 1)
            code, out, err = self.cli(*tests, "--after", ids, "--wait")
            self.assertEqual(code, 0, out + err)
            self.assertIn(f"waits for job {ids.replace(',', ', ')}", err)
            last = self.m.job(first[-1]["id"] + 1)
            self.assertTrue(all(self.m.job(j["id"])["finished"] <= last["started"] for j in first))
            self.m.set_held(True)
            one = json.loads(self.cli(*tests, "--parts", "2", "--only", "broken", "--json")[1])["jobs"][0]["id"]
            self.let_go_after(one + 2)
            code, out, err = self.cli(*tests, "--after", str(one), "--wait")
            self.assertEqual(code, 130, out + err)
            self.assertIn(f"job {one}, which it waited for, failed", err)

    def test_every_other_ending(self):
        tests = self.TESTS
        self.assertEqual(self.cli(*tests, "--wait")[0], 0)
        with self.subTest("nothing was tested"):
            self.assertEqual(self.cli(*tests, "--only", "nothing", "--wait")[0], 2)
            code, out, err = self.cli("submit", "--project", "Harbor", "--kind", "Missing", "--wait")
            self.assertEqual(code, 2, out + err)
            self.assertIn("its program is not on this machine", err)
            code, out, err = self.cli(*tests, "--commit", "b" * 40, "--wait")
            self.assertEqual(code, 2, out + err)
            self.assertIn("Push it first", err)
        with self.subTest("timed out, and cancelled"):
            code, out, err = self.cli("submit", "--project", "Harbor", "--kind", "Quick", "--only", "slow", "--wait")
            self.assertEqual(code, 124, out + err)
            job = json.loads(self.cli(*tests, "--only", "slow", "--after", "1", "--json")[1])["jobs"][0]["id"]
            self.assertEqual(self.cli("jobs", "status", str(job))[0], 3)
            self.assertEqual(self.cli("jobs", "cancel", str(job))[0], 0)
            code, out, err = self.cli("jobs", "status", str(job), "--wait")
            self.assertEqual(code, 130, out + err)

    def test_from_another_machine_and_refusals(self):
        tests = self.TESTS
        self.assertEqual(self.cli(*tests)[0], 0)        # job 1 is this PC's
        with self.subTest("from another machine, with its own key"):
            two, one = ("--config", str(self.root / "NODE-02.json")), ("--config", str(self.root / "NODE-01.json"))
            code, out, err = self.cli(*tests, "--wait", via=two)
            self.assertEqual(code, 0, out + err)
            self.assertIn("part 1/1", out)
            self.assertIn("submit from NODE-02", [j["requested_by"] for j in self.m.view()["jobs"]])
            code, out, err = self.cli("jobs", "status", "1", via=two)
            self.assertEqual((code, "No job 1" in err), (2, True))
            code, out, err = self.cli(*tests, via=one)
            self.assertEqual((code, "submitFrom" in err), (2, True))
            for k in ("NODE-01.key", "NODE-02.key"):
                self.assertNotIn((self.root / k).read_text(), out + err)
            # The same without the package, as on a build machine: the files beside node_worker.py, and the remembered settings.
            beside = self.root / "node"
            beside.mkdir()
            for f in ("submit.py", "agent_status.py", "node_worker.py", "machine_queue.py"):
                shutil.copy(HERE / f, beside)
            out = subprocess.run([sys.executable, str(beside / "submit.py"), *tests[1:], "--wait"], cwd=self.src, capture_output=True, text=True, timeout=120,
                                 stdin=subprocess.DEVNULL, env={**{k: v for k, v in self.env.items() if k != "PYTHONPATH"}, "FLETCHERY_AGENT_CONFIG": two[1],
                                                                "FLETCHERY_PROFILE": str(self.free_profile())})
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        with self.subTest("refused, with what exists"):
            code, out, err = self.cli("submit", "--project", "Harbor", "--kind", "Nope")
            self.assertEqual((code, "Harbor Missing, Harbor Quick, Harbor Tests" in err), (2, True), err)

    def free_profile(self):
        """A profile whose port nobody listens on, so the command goes on to the worker API and never meets a real backend."""
        path = self.root / "none.json"
        path.write_text(json.dumps({"workers": {"dashboardPort": free_port()}}))
        return path


if __name__ == "__main__":
    unittest.main()

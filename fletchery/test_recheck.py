"""Tests for recheck.py: python fletchery/test_recheck.py"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import devwatch  # noqa: E402
import recheck  # noqa: E402

REPO = "Acme/Game"


class FakeGitHub:
    def __init__(self, fail=(), prs=None):
        self.calls, self.fail = [], set(fail)
        self.prs = prs or {}

    def api(self, path, method="GET", body=None, paginate=False, fresh=False):
        if method == "POST":
            self.calls.append((method, path))
        if path in self.fail:
            raise RuntimeError("403")
        if method == "GET":
            assert fresh
            return self.prs.get(path, pull())
        return {}


def pull(base="Test-Staging", head="a" * 40, state="open", draft=False):
    return {"state": state, "draft": draft, "head": {"sha": head}, "base": {"ref": base}}


def group(cause, runner, prs, tests=("No result: the machine stayed busy",), repo=REPO):
    return {"cause": cause, "check": "PR check / Compile and test", "repo": repo, "runner": runner, "tests": list(tests),
            "prs": [{"repo": repo, "number": n, "job": j, "check": "PR check / Compile and test",
                     "base": "Test-Staging", "head_sha": "a" * 40} for n, j in prs]}


def snap(problems, blockers=(), machines=None, partial=False):
    return {"pr_count_status": {"partial": partial}, "fresh": {"error": ""}, "problems": list(problems), "blockers": list(blockers),
            "runners": [{"name": "MY-PC-unreal-pr", "machine": "Desk PC"}, {"name": "NODE-unreal-pr", "machine": "NODE"}],
            "machines": machines or [{"name": "Desk PC", "host": "MY-PC", "key": "DESK-PC", "online": True},
                                     {"name": "NODE", "host": "NODE", "key": "NODE", "online": True}]}


class RecheckTest(unittest.TestCase):
    def make(self, state, gh=None, **k):
        self.gh = gh or FakeGitHub()
        self.lines = []
        self.at = [1_800_000_000.0]
        k.setdefault("enabled", True)
        return recheck.Recheck(self.gh, self.lines.append, snapshot=lambda: state["snap"], clock=lambda: self.at[0], **k)

    def test_it_is_off_unless_asked_for(self):
        class Never:
            def api(self, *a, **k):
                raise AssertionError("asked GitHub while off")
        x = recheck.Recheck(Never(), print, snapshot=lambda: {})
        x.tick()
        self.assertFalse(x.enabled)

    def test_reruns_machine_failures_only_and_once_per_job(self):
        state = {"snap": snap([group("machine", "NODE-unreal-pr", [(11, 101), (12, 102)]),
                               group("own", "NODE-unreal-pr", [(13, 103)]), group("cancelled", "", [(14, 104)]),
                               group("base", "NODE-unreal-pr", [(15, 105)])])}
        r = self.make(state)
        out = r.round()
        self.assertEqual([(d["pr"], d["job"]) for d in out], [(11, 101), (12, 102)])
        self.assertEqual(self.gh.calls, [("POST", f"repos/{REPO}/actions/jobs/101/rerun"), ("POST", f"repos/{REPO}/actions/jobs/102/rerun")])
        self.assertEqual(r.round(), [])                     # the same failed job is never re-run twice
        self.assertIn("re-run: #11", self.lines[0])

    def test_leaves_checks_alone_while_their_machine_is_in_trouble(self):
        dead = {"key": "deadhold:MY-PC:2026-11-20T17:32:29Z", "title": "Desk PC: a run holds the machine but its process is gone"}
        state = {"snap": snap([group("machine", "MY-PC-unreal-pr", [(11, 101)], tests=("Cleanup failed",)),
                               group("machine", "NODE-unreal-pr", [(12, 102)])], blockers=[dead])}
        r = self.make(state)
        self.assertEqual([d["pr"] for d in r.round()], [12])
        self.assertRegex(r.view()["waiting"][0]["why"], "Desk PC is in trouble")
        state["snap"] = snap([group("machine", "MY-PC-unreal-pr", [(11, 101)])])     # the hold cleared
        self.assertEqual([d["pr"] for d in r.round()], [11])

    def test_waits_while_the_base_branch_is_red(self):
        s = snap([{**group("machine", "NODE-unreal-pr", [(11, 101)]), "base": "Test-Staging"}])
        s["bases"] = [{"repo": REPO, "branch": "Test-Staging", "state": "red", "required": True}]
        state = {"snap": s}
        r = self.make(state)
        self.assertEqual(r.round(), [])
        self.assertRegex(r.view()["waiting"][0]["why"], "Test-Staging is red")
        s["bases"][0]["state"] = "green"
        self.assertEqual([d["pr"] for d in r.round()], [11])

    def test_grouped_failures_keep_each_prs_base_and_commit(self):
        failures = [dict(repo=repo, number=11, title="Test", url="", base=base, head_sha=head,
                         check="Compile and test", cause="machine", runner="NODE-unreal-pr", job=job)
                    for repo, base, head, job in [(REPO, "main", "b" * 40, 101),
                                                  ("Other/Game", "Test-Staging", "a" * 40, 102)]]
        s = snap(devwatch.rules.problems(failures))
        s["bases"] = [{"repo": "Other/Game", "branch": "Test-Staging", "state": "red", "required": True}]
        gh = FakeGitHub(prs={f"repos/{REPO}/pulls/11": pull(base="main", head="b" * 40)})
        r = self.make({"snap": s}, gh=gh)
        self.assertEqual([d["job"] for d in r.round()], [101])
        self.assertEqual(r.view()["waiting"][0]["repo"], "Other/Game")
        self.assertIn("Test-Staging is red", r.view()["waiting"][0]["why"])

    def test_retry_requires_current_ready_pr_and_can_recover_from_failed_read(self):
        changed = {11: pull(head="b" * 40), 12: pull(base="main"), 13: pull(state="closed"), 14: pull(draft=True)}
        path = f"repos/{REPO}/pulls/15"
        gh = FakeGitHub(prs={f"repos/{REPO}/pulls/{n}": pr for n, pr in changed.items()}, fail={path})
        state = {"snap": snap([group("machine", "NODE-unreal-pr", [(n, n + 100) for n in range(11, 16)])])}
        r = self.make(state, gh=gh)
        self.assertEqual(r.round(), [])
        self.assertEqual(gh.calls, [])
        self.assertIn("could not confirm", r.view()["waiting"][-1]["why"])
        gh.fail.clear()
        self.assertEqual([d["pr"] for d in r.round()], [15])

    def test_restarting_or_silent_machine_gets_no_reruns(self):
        machines = [{"name": "Desk PC", "host": "MY-PC", "key": "DESK-PC", "online": True, "restart": {"state": "sent"}},
                    {"name": "NODE", "host": "NODE", "key": "NODE", "online": False}]
        state = {"snap": snap([group("machine", "MY-PC-unreal-pr", [(11, 101)]), group("machine", "NODE-unreal-pr", [(12, 102)])], machines=machines)}
        self.assertEqual(self.make(state).round(), [])

    def test_limits_per_round_and_per_pr_per_day(self):
        state = {"snap": snap([group("machine", "NODE-unreal-pr", [(n, 100 + n) for n in range(1, 6)])])}
        r = self.make(state)
        self.assertEqual(len(r.round()), recheck.PER_TICK)
        self.assertEqual(len(r.round()), 2)
        # PR 1 fails for the machine again and again: two automatic re-runs a day, then it waits for a person
        state["snap"] = snap([group("machine", "NODE-unreal-pr", [(1, 201)])])
        self.assertEqual(len(r.round()), 1)
        state["snap"] = snap([group("machine", "NODE-unreal-pr", [(1, 202)])])
        self.assertEqual(r.round(), [])
        self.assertRegex(r.view()["waiting"][0]["why"], "needs a look")
        self.at[0] += recheck.DAY + 1
        self.assertEqual(len(r.round()), 1)

    def test_partial_read_decides_nothing_and_off_switch(self):
        state = {"snap": snap([group("machine", "NODE-unreal-pr", [(11, 101)])], partial=True)}
        self.assertEqual(self.make(state).round(), [])
        state["snap"] = snap([group("machine", "NODE-unreal-pr", [(11, 101)])])
        r = self.make(state, enabled=False)
        r.tick()
        self.assertEqual(self.gh.calls, [])

    def test_one_unread_repo_does_not_block_the_other(self):
        other = "Other/Game"
        s = snap([group("machine", "NODE-unreal-pr", [(11, 101)]),
                  group("machine", "NODE-unreal-pr", [(12, 102)], repo=other)], partial=True)
        s["pr_count_status"]["stale"] = {other: "2026-11-26T00:00:00Z"}
        state = {"snap": s}
        r = self.make(state)
        self.assertEqual([d["pr"] for d in r.round()], [11])
        self.assertRegex(r.view()["waiting"][0]["why"], "did not fully read Other/Game")

    def test_a_named_repo_error_only_skips_that_repo(self):
        other = "Other/Game"
        s = snap([group("machine", "NODE-unreal-pr", [(11, 101)]),
                  group("machine", "NODE-unreal-pr", [(12, 102)], repo=other)])
        s["fresh"]["error"] = f"{other}: 500 from GitHub"
        state = {"snap": s}
        r = self.make(state)
        self.assertEqual([d["pr"] for d in r.round()], [11])
        self.assertRegex(r.view()["waiting"][0]["why"], "did not fully read Other/Game")

    def test_refused_rerun_is_asked_once_and_state_survives(self):
        with tempfile.TemporaryDirectory() as d:
            state = {"snap": snap([group("machine", "NODE-unreal-pr", [(11, 101), (12, 102)])])}
            gh = FakeGitHub(fail={f"repos/{REPO}/actions/jobs/101/rerun"})
            r = self.make(state, gh=gh, state_dir=d)
            self.assertEqual([x["pr"] for x in r.round()], [12])
            again = recheck.Recheck(gh, self.lines.append, state_dir=d, snapshot=lambda: state["snap"], clock=lambda: self.at[0])
            self.assertEqual(again.round(), [])
            self.assertEqual(len(gh.calls), 2)

    def test_tick_runs_a_round_every_five_minutes(self):
        state = {"snap": snap([group("machine", "NODE-unreal-pr", [(11, 101)])])}
        r = self.make(state)
        r.tick()
        state["snap"] = snap([group("machine", "NODE-unreal-pr", [(12, 102)])])
        r.tick()
        self.assertEqual(len(self.gh.calls), 1)
        self.at[0] += recheck.EVERY + 1
        r.tick()
        self.assertEqual(len(self.gh.calls), 2)

    def test_reruns_machine_failed_base_branch_when_machine_is_healthy(self):
        s = snap([])
        s["bases"] = [{"repo": REPO, "branch": "Test-Staging", "state": "red", "required": True, "checking": False,
                       "failing": [{"name": "PR check / Compile and test", "tests": []}],
                       "machine_failures": [{"name": "PR check / Compile and test", "job": 901, "runner": "NODE-unreal-pr",
                                             "cause": "machine", "tests": ["Check out failed"]}]}]
        state = {"snap": s}
        r = self.make(state)
        out = r.round()
        self.assertEqual([(d.get("branch"), d["job"]) for d in out], [("Test-Staging", 901)])
        self.assertEqual(self.gh.calls, [("POST", f"repos/{REPO}/actions/jobs/901/rerun")])
        self.assertEqual(r.round(), [])
        # Already checking: leave alone
        s["bases"][0]["checking"] = True
        s["bases"][0]["machine_failures"][0]["job"] = 902
        self.assertEqual(r.round(), [])
        # Machine in trouble: wait until healthy
        s["bases"][0]["checking"] = False
        s["blockers"] = [{"key": "jam:node:77", "title": "NODE jammed"}]
        self.assertEqual(r.round(), [])
        self.assertRegex(r.view()["waiting"][0]["why"], "NODE is in trouble")


class FlowFreshTest(unittest.TestCase):
    def test_untouched_prs_do_not_count_as_waiting(self):
        w = devwatch.DevWatch(github=None)
        seen = {}
        w.flow.compute = lambda repos, waiting, at, **k: seen.update(waiting) or {"all": {}, "repos": {}}
        at = 1_800_000_000.0
        iso = lambda ts: devwatch.now_iso_at(ts)
        pr = lambda repo, age_days: {"repo": repo, "draft": False, "checks": {"state": "passed"}, "updated": iso(at - age_days * 86400)}
        w.flow_now([pr("A/quiet", 20), pr("A/quiet", 30), pr("A/busy", 1), pr("A/busy", 10)], at)
        self.assertEqual(seen, {"A/busy": 1})


if __name__ == "__main__":
    unittest.main()

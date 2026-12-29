"""The Work list and the job view (work.py), with made-up projects: one row per piece of work, the stuck rules, routing,
logs, limits, and projects that show only a summary. Nothing here asks GitHub: answers come from tables below."""
import json
import re
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
import devwatch  # noqa: E402
import localjobs  # noqa: E402
import share  # noqa: E402
import runlog  # noqa: E402
import stuck  # noqa: E402
import work  # noqa: E402
import workhist  # noqa: E402

REPO, OTHER = "Tidewater-Games/Harbor", "Tidewater-Games/Lantern"
NOW = datetime.now().replace(hour=15, minute=0, second=0, microsecond=0).timestamp()      # "today" is never minutes old here
FIXTURE = Path(__file__).parent / "fixtures" / "work.json"


def at(minutes_ago: float) -> str:
    return datetime.fromtimestamp(NOW - minutes_ago * 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pull(n=12, branch="agent/boats", sha="a" * 40, **over):
    return {"number": n, "title": "Boats leave the harbor", "html_url": f"https://github.com/{REPO}/pull/{n}", "head": {"ref": branch, "sha": sha},
            "base": {"ref": "main"}, "user": {"login": "dev"}, "updated_at": at(30), "labels": [], **over}


def run(rid=7, status="in_progress", **over):
    return {"id": rid, "name": "PR check", "path": ".github/workflows/check.yml", "status": status, "event": "pull_request", "head_branch": "agent/boats",
            "head_sha": "a" * 40, "created_at": at(62), "run_started_at": at(62), "updated_at": at(1), "run_attempt": 1,
            "html_url": f"https://github.com/{REPO}/actions/runs/{rid}", "pull_requests": [{"number": 12}], **over}


def job(jid=70, status="in_progress", **over):
    return {"id": jid, "name": "Compile and test", "status": status, "runner_name": "TIDE-01-build" if status != "queued" else None,
            "labels": ["self-hosted", "unreal"], "created_at": at(62), "started_at": at(60), "run_attempt": 1,
            "steps": [{"number": 1, "name": "Checkout", "status": "completed", "conclusion": "success", "started_at": at(60), "completed_at": at(59)},
                      {"number": 2, "name": "Build", "status": "in_progress", "started_at": at(59)},
                      {"number": 3, "name": "Upload", "status": "queued"}], **over}


def runner(name="TIDE-01-build", online=True, busy=True, labels=("self-hosted", "unreal")):
    return {"id": abs(hash(name)) % 10 ** 6, "name": name, "status": "online" if online else "offline", "busy": busy,
            "labels": [{"name": x} for x in labels]}


def lease(rid=7, **work_):
    return {"purpose": f"PR check #12 (GitHub run {rid})", "since": at(58), "alive": True, "work": {"at": at(0), **work_}}


class Client:
    remaining, wait_until = 4000, 0

    def __init__(self):
        self.answers, self.asked = {}, []

    def get(self, path):
        self.asked.append(path)
        for prefix, answer in self.answers.items():
            if path.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise devwatch.GitHubError(404, "Not Found")


class Live:
    """The parts of the feed that work.py reads."""
    def __init__(self, **over):
        self._lock = threading.RLock()
        self.runs, self.jobs, self.prs, self.checks, self.merged, self.closed, self.pushes = {}, {}, {}, {}, {}, {}, {}
        self.runners = {"Tidewater-Games": [runner()], REPO: [], OTHER: []}
        self.repos = [{"full_name": REPO, "org": True}, {"full_name": OTHER, "org": True}]
        self.reports, self.stale_counts, self.partial_jobs, self.no_result, self.fail_notes = {}, {}, {}, {}, {}
        self.last_ok, self.error, self.started = at(0), "", at(600)
        self.gh = Client()
        self.beats, self.rows = [], []
        self.presence = SimpleNamespace(current=lambda: self.beats)
        self.store = SimpleNamespace(query=lambda sql, args=(): self.rows)
        for k, v in over.items():
            setattr(self, k, v)

    def feed_stale_after(self):
        return 180

    def display(self, host):
        return {"TIDE-01": "Slipway"}.get(host, host)

    def machine_of(self, name, labels=()):
        return re.sub(r"-build$", "", name)

    def projects_now(self, repos=None):
        return [{"name": "Harbor", "repos": [REPO]}, {"name": "Lantern", "repos": [OTHER]}]

    def report(self, host="TIDE-01", minutes=0, **data):
        self.reports[host] = {"at": at(minutes), "data": {"host": host, **data}}


class Base(unittest.TestCase):
    conf: dict = {}

    def setUp(self):
        self.now = NOW
        self.status = {}
        self.live = Live()

    def make(self, live=None, conf=None, state=None, **k):
        self.live = live or self.live
        self.w = work.Work(self.live, lambda: self.status, state, None, conf or self.conf, clock=lambda: self.now, **k)
        return self.w

    def rows(self, snapshot=None):
        if not hasattr(self, "w"):
            self.make()
        self.snap = {"projects": self.live.projects_now(), **(snapshot or {})}
        self.view = self.w.view(self.snap)
        return self.view["jobs"]

    def one(self, snapshot=None):
        rows = self.rows(snapshot)
        self.assertEqual(len(rows), 1, [(r["kind"], r["title"], r["state"]) for r in rows])
        return rows[0]

    def pr_with_run(self, **job_over):
        self.live.prs, self.live.runs, self.live.jobs = {REPO: [pull()]}, {REPO: [run()]}, {7: [job(**job_over)]}


class OneRow(Base):
    def test_pr_run_agent_queue_and_helper_are_one_row(self):
        self.pr_with_run()
        self.status = {"repo": REPO, "merge": {"busy": "#12: resolving conflicts"}}
        self.live.report(lease={"purpose": "Harbor film", "since": at(20), "alive": True}, queue=[{"purpose": "PR check #12 (GitHub run 7)", "since": at(10)}])
        r = self.one({
            "agents": [{"agent": "Claude", "source": "heartbeat", "repo": REPO, "number": 12, "branch": "agent/boats", "title": "Boats", "state": "Working",
                        "step": "fixing a test", "where": "Slipway", "since": at(70), "last": at(2)}],
            "machines": [{"name": "Slipway", "host": "TIDE-01", "online": True, "last_report": at(0), "activities": [
                {"title": "PR check #12 (GitHub run 7)", "kind": "queued", "since": at(10), "position": 1}]}]})
        self.assertEqual((r["kind"], r["pr"], r["group"]), ("pr", 12, "running"))
        self.assertEqual([a["name"] for a in r["agents"]], ["Claude", "Merge helper"])

    def test_a_branch_that_gets_a_pr_moves_into_its_row_and_keeps_its_agent(self):
        agent = {"agent": "Claude", "source": "heartbeat", "repo": REPO, "number": 0, "branch": "agent/boats", "title": "Boats", "state": "Working",
                 "step": "writing the dock", "where": "Slipway", "since": at(70), "last": at(2)}
        before = self.one({"agents": [agent]})
        self.assertEqual((before["group"], before["state"], before["kind"]), ("coding", "coding", "agent"))
        self.live.prs = {REPO: [pull()]}
        after = self.one({"agents": [agent]})
        self.assertEqual((after["kind"], after["pr"], after["agents"]), ("pr", 12, before["agents"]))
        self.assertEqual(self.w.job(before["id"])["id"], after["id"])      # an open page finds it under its old id

    def test_a_fresh_push_is_coding_until_it_is_closed(self):
        self.live.pushes = {REPO: [{"branch": "claude/lamps", "at": at(20)}]}
        r = self.one()
        self.assertEqual((r["group"], r["state"], r["branch"], r["agents"][0]["state"]), ("coding", "coding", "claude/lamps", "pushed"))
        self.live.closed = {REPO: [{"branch": "claude/lamps", "at": at(10)}]}
        self.assertEqual(self.rows(), [])

    def test_an_old_push_goes_in_the_quiet_pushed_list(self):
        self.live.pushes = {REPO: [{"branch": "claude/lamps", "at": at(5 * 60)}]}
        r = self.one()
        self.assertEqual((r["group"], r["state"], r["branch"], r["since"], r["last"], r["agents"][0]["state"]),
                         ("pushed", "pushed", "claude/lamps", at(5 * 60), at(5 * 60), "pushed"))
        j = self.w.job(r["id"])
        self.assertEqual((j["verdict"]["state"], j["verdict"]["head"], j["verdict"]["why"]), ("pushed", "Pushed branch", "No pull request yet."))
        self.live.closed = {REPO: [{"branch": "claude/lamps", "at": at(10)}]}
        self.assertEqual(self.rows(), [])

    def test_the_feed_marks_an_old_pushed_branch_as_pushed(self):
        old = {"agent": "Claude", "source": "github", "repo": REPO, "number": 0, "branch": "claude/lamps", "title": "claude/lamps",
               "state": "Pushed, no PR yet", "last": at(5 * 60), "active": False}
        r = self.one({"agents": [old]})
        self.assertEqual((r["group"], r["state"], r["since"]), ("pushed", "pushed", at(5 * 60)))
        fresh = {**old, "branch": "claude/fresh", "title": "claude/fresh", "state": "Coding, no PR yet", "last": at(10), "active": True}
        r = self.one({"agents": [fresh]})
        self.assertEqual((r["group"], r["state"], r["since"]), ("coding", "coding", at(10)))

    def test_an_old_push_with_a_live_agent_stays_coding_or_leaves_the_push_quiet(self):
        self.live.pushes = {REPO: [{"branch": "claude/lamps", "at": at(5 * 60)}]}
        beat = {"agent": "Claude", "source": "heartbeat", "repo": REPO, "number": 0, "branch": "claude/lamps", "title": "lamps", "state": "Working",
                "step": "fixing the lamp", "where": "Slipway", "since": at(10), "last": at(1)}
        r = self.one({"agents": [beat]})
        self.assertEqual((r["group"], r["state"], r["branch"], r["step"], r["agents"][0]["state"]), ("coding", "coding", "claude/lamps", "fixing the lamp", "working"))
        session = {"agent": "Claude", "source": "session", "repo": "", "number": 0, "branch": "", "title": "Lamp work", "state": "Working",
                   "step": "in Harbor", "where": "Slipway", "since": at(10), "last": at(1)}
        rows = self.rows({"agents": [session]})
        self.assertEqual(sorted((x["group"], x["state"], x["title"]) for x in rows),
                         [("coding", "coding", "Lamp work"), ("pushed", "pushed", "claude/lamps")])
        self.assertEqual(sum(1 for x in rows if x["group"] == "coding"), 1)

    def test_a_pushed_branch_of_a_summary_project_says_only_that(self):
        self.live.pushes = {OTHER: [{"branch": "claude/PRIVATE-LAMPS", "at": at(5 * 60)}]}
        self.make(conf={"detail": {"Lantern": "summary"}})
        r = self.one()
        self.assertEqual((r["group"], r["state"], r["title"], r["project"], r["detail"]), ("pushed", "pushed", "Lantern: pushed branch", "Lantern", "summary"))
        self.assertNotIn("PRIVATE", json.dumps([self.view, self.w.job(r["id"])]))

    def test_the_same_session_seen_twice_is_one_agent(self):
        self.live.beats = [{"session": "s1", "state": "working"}]
        self.live.report(sessions=[{"id": "s1", "since": at(60)}])
        rows = self.rows({"agents": [
            {"agent": "Claude", "source": "heartbeat", "repo": REPO, "branch": "agent/boats", "title": "Boats", "state": "Working", "since": at(60), "last": at(1), "where": "Slipway"},
            {"agent": "Claude", "source": "session", "title": "Claude in Harbor", "state": "Working", "since": at(60), "last": at(1), "where": "Slipway", "step": "in Harbor"}]})
        self.assertEqual(len(rows), 1)

    def test_a_rerun_keeps_the_id_and_shows_the_attempt(self):
        self.live.runs = {REPO: [run(event="push", head_branch="main", pull_requests=[], status="completed", conclusion="failure")]}
        first = self.one()
        self.assertEqual((first["group"], first["state"]), ("attention", "failed"))
        self.live.runs = {REPO: [run(event="push", head_branch="main", pull_requests=[], run_attempt=2)]}
        self.live.jobs = {7: [job(run_attempt=2)]}
        again = self.one()
        self.assertEqual((again["id"], again["state"]), (first["id"], "running"))
        self.assertEqual(self.w.job(again["id"])["facts"]["attempt"], 2)

    def test_a_failed_check_marked_as_handled(self):
        self.live.prs = {REPO: [pull()]}
        check = {"id": 70, "name": "Compile and test", "status": "completed", "conclusion": "failure", "completed_at": at(5)}
        self.live.checks = {(REPO, "a" * 40): [check]}
        r = self.one()
        self.w.handle(r["id"], r["marks"])
        r = self.one()
        self.assertEqual((r["group"], r["state"]), ("waiting", "failed"))      # the pull request is still open
        self.live.checks = {(REPO, "a" * 40): [{**check, "id": 71}]}            # it ran again and failed again
        self.assertEqual(self.one()["group"], "attention")

    def test_a_newer_run_of_the_same_check_replaces_a_failure(self):
        old = run(5, "completed", conclusion="failure", event="push", head_branch="main", pull_requests=[], updated_at=at(90))
        self.live.runs = {REPO: [old, run(6, "completed", conclusion="success", event="push", head_branch="main", pull_requests=[])]}
        self.assertEqual({(r["state"], r["group"]) for r in self.rows()}, {("failed", "done"), ("done", "done")})

    def test_a_draft_waits_for_its_author_whatever_its_checks_say(self):
        for conclusion in ("failure", "cancelled", "success"):
            for draft in (True, False):
                with self.subTest(conclusion=conclusion, draft=draft):
                    self.live.prs = {REPO: [pull(1, "a", "1" * 40, title="Boats", draft=draft)]}
                    self.live.checks = {(REPO, "1" * 40): [{"id": 1, "name": "Test", "conclusion": conclusion, "status": "completed", "completed_at": at(5)}]}
                    r = self.one()
                    self.assertEqual(r["group"], "waiting" if draft or conclusion == "success" else "attention")
                    if draft:
                        self.assertEqual((r["state"], r["step"], r["waitingFor"]), ("waiting", "Draft", "its author"))
                    if conclusion == "failure":
                        self.assertEqual([f["name"] for f in self.w.job(r["id"])["failures"]], ["Test"])

    def test_a_run_started_by_hand_clears_a_scheduled_failure(self):
        base = {"head_branch": "main", "pull_requests": []}
        old = run(5, "completed", conclusion="failure", event="schedule", updated_at=at(90), **base)
        cases = [("PR check", "success", "done"), ("PR check", "failure", "attention"), ("Try the south pier", "success", "attention")]
        for title, conclusion, group in cases:
            with self.subTest(title=title, conclusion=conclusion):
                new = run(6, "completed", conclusion=conclusion, event="workflow_dispatch", display_title=title, **base)
                self.live.runs = {REPO: [old, new]}
                first = next(r for r in self.rows() if r["url"].endswith("/5"))
                self.assertEqual((first["state"], first["group"]), ("failed", group))

    def test_a_build_and_its_machine_job_are_one_row(self):
        self.status = {"repo": REPO, "project": "Harbor", "builds": {"builds": [{"id": "b1", "version": "1.4", "state": "running", "job": 4, "machine": "Slipway", "started": at(9), "ref": "main"}]},
                       "machines": {"machines": [{"name": "Slipway", "online": True, "job": {"id": 4}}],
                                    "jobs": [{"id": 4, "recipe": "package", "state": "running", "started": at(9), "log_bytes": 10,
                                              "steps": [{"name": "Get the code", "state": "passed", "start": at(9), "end": at(8)}, {"name": "Cook", "state": "running", "start": at(8)}]}]}}
        self.make(job_log=lambda n: f"line of job {n}\npassword=hunter2")
        r = self.one({"machines": [{"name": "Slipway", "host": "TIDE-01", "online": True, "last_report": at(0),
                                    "activities": [{"title": "package (job #4)", "fletchery": True, "since": at(9)}]}]})
        self.assertEqual((r["kind"], r["step"], r["machine"]), ("build", "Cook", "Slipway"))
        j = self.w.job(r["id"])
        self.assertEqual([(s["name"], s["state"], s["hasLog"]) for s in j["steps"]], [("Get the code", "done", False), ("Cook", "running", True)])
        got = self.w.job_log_tail(r["id"])
        self.assertEqual((got["source"], got["lines"]), ("machine", ["line of job 4", "password=[hidden]"]))

    def test_a_machine_that_is_off_or_away_is_no_job(self):
        silent = {"name": "Slipway", "host": "TIDE-01", "online": False, "last_report": at(30), "activities": []}
        self.assertEqual([r["title"] for r in self.rows({"machines": [silent]})], ["Slipway stopped reporting"])
        for flag in ("off", "away"):
            self.assertEqual(self.rows({"machines": [{**silent, flag: True}]}), [], flag)

    def test_order_and_today_only(self):
        self.live.prs = {REPO: [pull(1, "a", "1" * 40, title="Fails"), pull(2, "b", "2" * 40, title="Passed"), pull(3, "c", "3" * 40, title="Runs")]}
        done = {"status": "completed", "completed_at": at(5)}
        self.live.checks = {(REPO, "1" * 40): [{"id": 1, "name": "Test", "conclusion": "failure", **done}],
                            (REPO, "2" * 40): [{"id": 2, "name": "Test", "conclusion": "success", **done}],
                            (REPO, "3" * 40): [{"id": 3, "name": "Test", "status": "in_progress", "started_at": at(3)}]}
        self.live.merged = {REPO: [pull(4, "d", merged_at=at(30), title="Merged"), pull(5, "e", merged_at=at(60 * 30), title="Yesterday")]}
        self.assertEqual([(r["title"], r["group"]) for r in self.rows()],
                         [("Fails", "attention"), ("Runs", "running"), ("Passed", "waiting"), ("Merged", "done")])

    def test_a_cancelled_check_needs_a_rerun(self):
        self.live.prs = {REPO: [pull()]}
        self.live.checks = {(REPO, "a" * 40): [{"id": 1, "name": "Test", "status": "completed", "conclusion": "cancelled", "completed_at": at(5)}]}
        r = self.one()
        self.assertEqual((r["group"], r["state"], r["note"]), ("attention", "cancelled", "Needs to be run again"))

    def test_snoozed_only_when_every_alert_is(self):
        self.pr_with_run()
        alerts = {"firing": [{"key": f"step:{REPO}:7", "title": "Long step", "snoozed_until": NOW + 3600}], "pending": []}
        self.assertEqual(self.one({"alerts": alerts})["snoozed"], at(-60))
        alerts["firing"].append({"key": f"long:{REPO}:7", "title": "Long run"})
        self.assertIsNone(self.one({"alerts": alerts})["snoozed"])


class Alerts(Base):
    """Branches, issues, stopped merging and every other alert: on the work they are about, else in a row of their own."""
    def look(self, *blockers, told=True, **snap):
        blockers = [{"kind": "stuck", "title": b["key"], "detail": "", "url": "", "since": at(30), "repo": "", **b} for b in blockers]
        return self.rows({"blockers": blockers, "alerts": {"firing": blockers if told else [], "pending": []}, **snap})

    def test_a_failing_branch_takes_its_failed_runs(self):
        on_main = {"event": "push", "head_branch": "main", "pull_requests": [], "display_title": "Boats (#12)"}
        self.live.runs = {REPO: [run(9, "completed", conclusion="failure", updated_at=at(20), **on_main),
                                 run(8, "completed", conclusion="failure", updated_at=at(25), **{**on_main, "name": "Docs", "path": "docs.yml"})]}
        self.live.jobs = {9: [job(90, "completed", conclusion="failure")]}
        base = {"repo": REPO, "branch": "main", "state": "red", "sha": "ab" * 6, "since": at(50), "failing": [{"name": "Compile and test", "tests": ["Boats float"]}],
                "fixes": [{"number": 14}], "held": 2, "waiting": [], "required": True}
        rows = self.look({"key": f"base:{REPO}:main", "kind": "base", "title": "main is red", "repo": REPO}, bases=[base])
        self.assertEqual([(r["kind"], r["state"], r["group"], r["title"], r["branch"], r["step"], r["since"]) for r in rows if r["kind"] == "base"],
                         [("base", "failed", "attention", "main is failing", "main", "Compile and test", at(50))])
        self.assertEqual(len([r for r in rows if r["kind"] == "run"]), 1)       # the docs run failed something else
        rid = next(r["id"] for r in rows if r["kind"] == "base")
        j = self.w.job(rid)
        self.assertEqual(j["failures"], [{"name": "Boats float", "message": "In Compile and test"}])
        self.assertEqual(j["verdict"]["why"], "Failing: Compile and test. A fix is in line: #14. 2 open pull requests fail a check with the same name.")
        self.assertEqual(([a["id"] for a in j["actions"]], j["facts"]["commit"]), (["rerun-9", "open", "snooze", "handled"], "a" * 40))
        self.assertEqual(self.w.job(work.work_id("run", f"{REPO}/9"))["id"], rid)                  # the run's own id still opens it
        self.assertEqual(self.w.id_of_alert(f"base:{REPO}:main"), rid)

    def test_a_branch_that_waits_for_checks(self):
        base = {"repo": REPO, "branch": "main", "state": "checking", "sha": "ab" * 6, "waiting": ["Compile and test"], "required": True}
        rows = self.look(bases=[base, {**base, "branch": "dev", "waiting": [], "reason": "GitHub gave no rules"}, {**base, "branch": "old", "state": "green"}])
        self.assertEqual(sorted(((r["kind"], r["state"], r["group"], r["title"], r["waitingFor"]) for r in rows), key=str),
                         [("base", "waiting", "waiting", "dev: check status incomplete", None),
                          ("base", "waiting", "waiting", "main is waiting for required checks", "Compile and test")])
        self.live.runs = {REPO: [run(9, "queued", event="push", head_branch="main", pull_requests=[])]}
        self.assertEqual([r["kind"] for r in self.look(bases=[base])], ["run"])

    def test_issues_merging_runners_and_the_rest_have_rows(self):
        rows = self.look({"key": f"label:{REPO}:31", "kind": "label", "title": "#31 needs you: Choose a lamp", "repo": REPO, "url": f"https://github.com/{REPO}/issues/31"},
                         {"key": f"flow:{REPO}", "kind": "flow", "title": "Nothing has merged in Harbor for 9 h", "detail": "every check waits", "repo": REPO},
                         {"key": "runner:TIDE-01-build", "kind": "runner", "title": "Runner TIDE-01-build is offline"},
                         {"key": "feed", "kind": "feed", "title": "GitHub can't be read right now"},
                         {"key": "disk:TIDE-01:E:", "kind": "disk", "title": "Slipway: E: is nearly full"}, {"key": "jam:tide-01:stuck", "title": "Slipway is jammed"},
                         {"key": f"queued:{REPO}:999", "title": "A run nobody lists", "repo": REPO}, {"key": "new-kind:x", "title": "Something new"})
        self.assertEqual({(r["kind"], r["state"], r["title"], r["machine"]) for r in rows},
                         {("issue", "needs", "#31 needs you: Choose a lamp", None), ("flow", "needs", "Nothing has merged in Harbor for 9 h", None),
                          ("runner", "offline", "Runner TIDE-01-build is offline", "Slipway"), ("feed", "needs", "GitHub can't be read right now", None),
                          ("machine", "stuck", "Slipway is jammed", "Slipway"), ("alert", "stuck", "A run nobody lists", None),
                          ("alert", "needs", "Something new", None)})
        self.assertEqual({r["group"] for r in rows}, {"attention"})
        for r in rows:
            self.assertRegex(r["id"], work.ID)
            j = self.w.job(r["id"])
            self.assertEqual((j["verdict"]["state"], j["steps"]), (r["state"], []))
        disk = next(r["id"] for r in rows if r["kind"] == "machine")
        self.assertEqual([b["title"] for b in self.w.job(disk)["facts"]["blockers"]], ["Slipway: E: is nearly full", "Slipway is jammed"])
        flow = self.w.job(next(r["id"] for r in rows if r["kind"] == "flow"))
        self.assertEqual((flow["verdict"]["why"], flow["project"]), ("every check waits", "Harbor"))

    def test_an_alert_about_known_work_makes_no_second_row(self):
        self.pr_with_run()
        self.live.checks = {(REPO, "a" * 40): [{"id": 70, "name": "Compile and test", "status": "in_progress"}]}
        rows = self.look({"key": f"label:{REPO}:12", "kind": "label", "repo": REPO}, {"key": f"step:{REPO}:7:Build", "repo": REPO},
                         {"key": f"checklong:{REPO}:70", "repo": REPO}, {"key": "problem:own-1", "kind": "check", "repo": REPO},
                         {"key": f"automerge:{REPO}:12", "repo": REPO}, problems=[{"key": "own-1", "repo": REPO, "prs": [{"number": 12}]}])
        self.assertEqual([r["kind"] for r in rows], ["pr"])
        self.assertEqual(len(self.w.job(rows[0]["id"])["facts"]["blockers"]), 5)
        self.assertEqual(self.w.id_of_alert("problem:own-1"), rows[0]["id"])
        self.assertIsNone(self.w.id_of_alert(f"flow:{REPO}"))

    def test_a_hold_that_takes_too_long_is_on_that_work(self):
        m = {"name": "Slipway", "host": "TIDE-01", "online": True, "last_report": at(0),
             "activities": [{"title": "Harbor film", "kind": "working", "since": at(400), "reservation_holder": True, "alive": True}]}
        rows = self.look({"key": f"longhold:TIDE-01:{at(400)}"}, machines=[m])
        self.assertEqual([(r["title"], r["kind"]) for r in rows], [("Harbor film", "machine")])
        self.assertEqual(len(self.w.job(rows[0]["id"])["facts"]["blockers"]), 1)

    def test_an_alert_rule_that_is_off_still_has_a_row_without_a_snooze(self):
        rows = self.look({"key": f"flow:{REPO}", "kind": "flow", "repo": REPO}, told=False)
        self.assertEqual((rows[0]["kind"], rows[0]["snoozed"], [a["id"] for a in self.w.job(rows[0]["id"])["actions"]]), ("flow", None, ["handled"]))

    def test_a_summary_project_says_no_more_than_that(self):
        self.make(conf={"detail": {"Lantern": "summary"}})
        secret = {"repo": OTHER, "title": "PRIVATE", "detail": "PRIVATE", "url": f"https://github.com/{OTHER}/issues/3"}
        rows = self.look({**secret, "key": f"label:{OTHER}:3", "kind": "label"}, {**secret, "key": f"flow:{OTHER}", "kind": "flow"},
                         {**secret, "key": f"base:{OTHER}:PRIVATE", "kind": "base"}, {**secret, "key": f"queued:{OTHER}:5"},
                         {"key": "feed", "kind": "feed", "title": "GitHub can't be read right now", "detail": f"{OTHER}: 500"},
                         bases=[{"repo": OTHER, "branch": "PRIVATE", "state": "red", "sha": "ab" * 6, "failing": [{"name": "PRIVATE", "tests": ["PRIVATE"]}]}])
        self.assertEqual({r["kind"]: r.get("detail") for r in rows}, {"issue": "summary", "flow": "summary", "base": "summary", "alert": "summary", "feed": None})
        text = json.dumps([self.view, [self.w.job(r["id"]) for r in rows]])
        for word in ("PRIVATE", OTHER):
            self.assertNotIn(word, text)
        for key in (f"label:{OTHER}:3", f"flow:{OTHER}", f"base:{OTHER}:PRIVATE"):
            self.assertIsNone(self.w.id_of_alert(key))
        self.assertTrue(self.w.id_of_alert("feed"))


    def test_an_alert_marked_as_handled_returns_when_it_starts_again(self):
        def look(first, *more):
            rows = [{"kind": "stuck", "key": k, "title": k, "detail": "", "url": "", "since": at(m), "repo": "", "first": first} for m, k in enumerate(("disk:TIDE-01:E:", *more))]
            return self.one({"blockers": rows, "alerts": {"firing": rows, "pending": []}})
        r = look(5.0)
        self.w.handle(r["id"], r["marks"])
        self.assertEqual(look(5.0)["group"], "done")
        self.assertEqual(look(5.0, "commit:tide-01")["group"], "attention")      # another alert of the same machine
        self.assertEqual(look(9.0)["group"], "attention")

    def test_runs_without_jobs_are_one_quiet_row(self):
        old = {"status": "queued", "event": "push", "pull_requests": [], "updated_at": at(3000), "created_at": at(3000)}
        self.live.runs = {REPO: [run(i, **{**old, "head_branch": f"b{i}"}) for i in (5, 6)]}
        self.live.jobs = {5: [], 6: []}
        r = self.one()
        self.assertEqual((r["title"], r["group"], r["state"], r["since"], r["marks"]), ("2 runs without jobs", "waiting", "waiting", at(3000), None))
        j = self.w.job(r["id"])
        self.assertEqual((j["verdict"]["head"], len([a for a in j["actions"] if a["id"].startswith("cancel-")])), ("Nothing runs for them", 2))
        self.assertEqual(self.w.job(work.work_id("run", f"{REPO}/5"))["id"], r["id"])
        self.live.jobs = {5: []}      # the jobs of 6 were not read: nothing is known about it
        self.assertEqual(sorted(x["title"] for x in self.rows())[0], "A run without jobs")
        self.assertEqual(len(self.view["jobs"]), 2)


class Queue(Base):
    """What machines do, in the Live answer: whose it is, and why it waits."""
    def entries(self, holder="Harbor film", conf=None):
        self.pr_with_run()
        self.status = {"project": "Harbor", "repo": REPO, "builds": {"builds": [{"id": "b1", "version": "2.0", "state": "queued", "job": 5, "created": at(3)}]},
                       "machines": {"jobs": [{"id": 5, "recipe": "package", "state": "queued", "created": at(3)}]}}
        self.make(conf=conf)
        acts = [{"title": holder, "kind": "working", "since": at(30), "reservation_holder": True, "alive": True},
                {"title": "PR check #12 (GitHub run 7)", "kind": "queued", "since": at(9), "position": 1},
                {"title": "Fletchery build 2.0 (job #5)", "kind": "queued", "since": at(3), "detail": "running job #4 first · from main", "fletchery": True},
                {"title": "A script", "kind": "queued", "since": at(1)}]
        snap = {"machines": [{"name": "Slipway", "host": "TIDE-01", "online": True, "last_report": at(0), "activities": acts}],
                "building": [{**acts[0], "machine": "Slipway"}], "queue": {"pools": [], "holds": [{**a, "machine": "Slipway"} for a in acts[1:]]}}
        before = json.dumps(snap)
        self.rows(snap)
        got = self.w.label(snap)
        self.assertEqual(json.dumps(snap), before)      # the feed's own rows are not changed
        self.assertEqual(got["queue"]["holds"], [{**x, "machine": "Slipway"} for x in got["machines"][0]["activities"][1:]])
        self.assertIn("project", got["building"][0])
        return [(x["project"], x["why"]) for x in got["queue"]["holds"]]

    def test_project_and_reason(self):
        self.assertEqual(self.entries(), [("Harbor", "Behind Harbor film"), ("Harbor", "running job #4 first"), (None, "Behind Harbor film")])

    def test_work_behind_a_summary_project_does_not_name_it(self):
        self.assertEqual(self.entries("Lantern PRIVATE", {"detail": {"Lantern": "summary"}}), [("Harbor", None), ("Harbor", "running job #4 first"), (None, None)])
        r = next(r for r in self.view["jobs"] if r["pr"] == 12)
        self.assertEqual((r["project"], r.get("detail")), ("Harbor", None))
        self.assertNotIn("PRIVATE", json.dumps(self.view))


class Holds(Base):
    """A job that holds a machine and is no GitHub run: what the machine says of it is shown, and else one plain sentence."""
    def hold(self, title="Tools\\Build.ps1", minutes=30, machine=50, version="11", act=None, stats=None, **work_):
        self.make(conf=getattr(self, "detail", None))
        rec = {"purpose": title, "since": at(minutes), "alive": True, "owner": "local", "project": ""}
        for i in range(25):
            if work_:
                rec["work"] = {"at": at(0), **work_}
            self.live.report(stats={"cpu": machine, **(stats or {})}, lease=rec, version=version)
            self.live.reports["TIDE-01"]["at"] = devwatch.now_iso_at(self.now)
            self.w.observe()
            self.now += 15
        a = {"title": title, "kind": "working", "since": at(minutes), "reservation_holder": True, "alive": True, "detail": "holds the machine", **(act or {})}
        r = self.one({"machines": [{"name": "Slipway", "host": "TIDE-01", "online": True, "last_report": devwatch.now_iso_at(self.now), "activities": [a]}]})
        return r, self.w.job(r["id"])

    def log(self, **over):
        return {"at": at(-6), "started": at(29), "done": 55, "total": 89, "unit": "steps", "step": "Compile Hull.cpp", **over}

    def test_a_local_build_shows_project_step_and_count(self):
        r, d = self.hold(repo=REPO, cpu_cores=6.0, log=self.log())
        self.assertEqual((r["project"], r["step"], r["progress"]), ("Harbor", "Compile Hull.cpp", {"done": 55, "total": 89, "unit": "steps"}))
        self.assertEqual((d["verdict"]["state"], d["evidence"]["cpuCores"], d["evidence"]["unknown"], d["partial"]), ("running", 6.0, [], []))
        self.assertIsNotNone(d["evidence"]["lastLogAt"])

    def test_a_job_that_says_nothing_gets_one_sentence(self):
        r, d = self.hold(title="Lantern battle-c (7746175b)", version="8")
        self.assertEqual((r["project"], r["step"], r["progress"]), ("Lantern", None, None))
        self.assertEqual(d["verdict"]["why"], "This job gives no details: it was started on Slipway itself, not by GitHub, and has held it for 36 min.")
        self.assertEqual(d["partial"], ["Slipway runs an older reporter (version 8), which cannot send this job's steps, log or processor use"])

    def test_a_title_that_names_two_projects_or_a_part_of_one_proves_nothing(self):
        for title in ("Lantern art for Harbor", "Harbor-tools build", "Harbormaster", "D:/Harbor/x.ps1"):
            self.live = Live()
            self.assertIsNone(self.hold(title=title)[0]["project"], title)
        self.live = Live()
        self.assertEqual(self.hold(act={"project": "tidewater-games/lantern"})[0]["project"], "Lantern")

    def test_no_processor_time_is_unknown_not_idle(self):
        r, d = self.hold(cpu_cores=0.0, log=self.log(at=at(25)))
        self.assertEqual((r["state"], d["verdict"]["rule"], d["evidence"]["cpuCores"]), ("running", "quiet", None))
        self.live = Live()
        self.now = NOW
        r, d = self.hold(cpu_cores=0.02, log={"at": at(25)})            # a log that counts nothing may not be this job's
        self.assertEqual((r["state"], d["verdict"]["rule"], d["evidence"]["unknown"]), ("running", "normal", []))
        self.assertEqual(d["verdict"]["why"], "It has held Slipway for 36 min. It uses 0.02 of a core. Last log line 31 min ago.")

    def test_a_log_without_a_count_is_named_and_quoted(self):
        r, d = self.hold(title="Sail trial (4 meshes)", repo=REPO, cpu_cores=1.5, log={"at": at(-6), "file": "Import.log", "line": "Sail 5 from D:/x/y.fbx"})
        self.assertEqual((r["project"], r["step"]), ("Harbor", "Writing Import.log"))
        self.assertEqual(d["verdict"]["why"], "It has held Slipway for 36 min. It uses 1.5 cores. Its newest log, Import.log, last changed 15 s ago. Last line: Sail 5 from [a folder]")

    def test_a_summary_project_is_found_by_its_repository(self):
        self.detail = {"detail": {OTHER: "summary"}}
        r, d = self.hold(repo=OTHER, log=self.log(step="Compile PRIVATE.cpp"))
        self.assertEqual((r["detail"], r["step"]), ("summary", None))
        self.assertNotIn("PRIVATE", json.dumps([self.view, d]))

    def test_a_script_without_details(self):
        _, d = self.hold(act={"reservation_holder": False, "detail": ""})
        self.assertEqual(d["verdict"]["why"], "This job gives no details: it has run on Slipway for 36 min.")


class Verdicts(Base):
    """Every rule through the whole path: machine report to row."""
    def observe(self, cpu, machine, minutes=6, **work_):
        for i in range(int(minutes * 60 / 15) + 1):
            self.live.report(stats={"cpu": machine}, lease=lease(cpu_cores=cpu, **work_))
            self.live.reports["TIDE-01"]["at"] = devwatch.now_iso_at(self.now)
            self.w.observe()
            self.now += 15
        self.live.last_ok = devwatch.now_iso_at(self.now)

    def verdict(self):
        r = self.one()
        return r, self.w.job(r["id"])

    def test_silent_and_idle_is_stuck(self):
        self.pr_with_run()
        self.make()
        self.observe(0.0, 20, log_at=at(25))
        r, j = self.verdict()
        self.assertEqual((r["group"], r["state"], j["verdict"]["state"]), ("attention", "stuck", "stuck"))
        self.assertEqual((j["evidence"]["cpuCores"], j["evidence"]["lastLogAt"], j["evidence"]["processAlive"]), (0.0, at(25), True))

    def test_starved_stays_running_but_needs_attention(self):
        self.pr_with_run()
        self.make()
        self.observe(0.05, 99, log_at=at(25), busy_with=[{"name": "Harbor film", "cores": 14}])
        r, j = self.verdict()
        self.assertEqual((r["group"], r["state"], r["health"], r["note"]), ("attention", "running", "starved", "Getting almost no processor time"))
        self.assertEqual(j["evidence"]["busyWith"], [{"name": "Harbor film", "cores": 14}])

    def test_unknown_processor_use_is_slow_not_stuck(self):
        self.pr_with_run()
        self.live.report(lease=lease(log_at=at(25)))
        r, j = self.verdict()
        self.assertEqual((r["group"], r["state"], j["verdict"]["state"]), ("running", "running", "slow"))
        self.assertIn("processor use", j["evidence"]["unknown"])

    def test_busy_without_log_lines_is_fine(self):
        self.pr_with_run()
        self.make()
        self.observe(6.0, 60, log_at=at(25))
        self.assertEqual(self.verdict()[1]["verdict"]["state"], "running")

    def test_a_count_ends_when_the_check_writes_about_a_later_step(self):
        self.pr_with_run()
        stage = {"name": "Boat import", "state": "running", "at": at(5), "started": at(9), "done": 3, "total": 7, "quiet_limit": 3000}
        for later, progress in ((at(5), {"done": 3, "total": 7, "unit": None}), (at(2), {"done": 4, "total": 9, "unit": "tests"})):
            self.live.report(lease={**lease(stages=[stage]), "pipeline": {"phases": [], "specs": {"passed": 4, "failed": 0, "total": 9, "last_progress_at": later}}})
            r, j = self.verdict()
            self.assertEqual({k: j["evidence"]["progress"][k] for k in ("done", "total", "unit")}, progress)

    def counted(self, seconds_each, items, done=0, total=100, started=None, every=15):
        """`items` more items of a counted step, `seconds_each` apart, looked at as the backend does. Returns the count."""
        start = self.now
        while self.now - start < seconds_each * items:
            self.now += every
            self.look(done + int((self.now - start) // seconds_each), total, started)
        return done + items

    def look(self, done, total=100, started=None):
        self.live.report(lease=lease(stages=[{"name": "Boat import", "state": "running", "at": devwatch.now_iso_at(self.now),
                                              "started": started or at(0), "done": done, "total": total}]))
        self.live.reports["TIDE-01"]["at"] = self.live.last_ok = devwatch.now_iso_at(self.now)
        self.w.observe()

    def left(self):
        return self.verdict()[1]["evidence"]["etaSeconds"]

    def test_time_left_follows_the_pace_now(self):
        self.pr_with_run()
        self.make()
        done = self.counted(420, 20)
        self.assertAlmostEqual(self.left(), 80 * 420, delta=80 * 25)
        j = self.verdict()[1]
        self.assertEqual((j["verdict"]["rule"], j["verdict"]["head"]), ("hours-left", "Slow: about 9 h 20 min left"))
        done = self.counted(40, 30, done)      # 20 minutes later nothing of the slow start is left in it
        self.assertAlmostEqual(self.left(), 50 * 40, delta=50 * 4)
        self.assertEqual(self.verdict()[1]["verdict"]["rule"], "normal")
        self.counted(420, 3, done)             # and slower again
        self.assertGreater(self.left(), 47 * 100)

    def test_time_left_uses_the_average_until_enough_was_seen(self):
        self.pr_with_run()
        self.make()
        began = at(100)                        # Fletchery started again 100 minutes into the step: 50 items, 2 minutes each
        self.look(50, started=began)
        self.assertEqual(self.left(), 50 * 120)
        self.counted(40, 3, 50, started=began)
        self.assertGreater(self.left(), 47 * 100)
        self.counted(40, 12, 53, started=began)
        self.assertAlmostEqual(self.left(), 35 * 40, delta=35 * 4)

    def test_time_left_after_a_new_count_or_total(self):
        self.pr_with_run()
        self.make()
        done = self.counted(40, 20)
        self.look(done, 200)                   # more to do than it said
        self.assertAlmostEqual(self.left(), 180 * 40, delta=180 * 4)
        self.look(done, None)
        self.assertIsNone(self.left())
        self.look(2, 100)                      # started over: nothing of the old count is used
        self.assertIsNone(self.left())
        self.look(30, 100, started=devwatch.now_iso_at(self.now - 3000))      # another step, already further on
        self.assertEqual(self.left(), 70 * 100)

    def test_time_left_after_a_late_report(self):
        self.pr_with_run()
        self.make()
        done = self.counted(40, 20)
        self.now += 400                        # silent, while ten more were made
        self.live.last_ok = devwatch.now_iso_at(self.now)
        self.w.observe()
        self.assertIsNone(self.left())
        self.look(done + 10)
        self.assertAlmostEqual(self.left(), 70 * 40, delta=70 * 4)
        self.look(done + 10)                   # the same again
        self.assertAlmostEqual(self.left(), 70 * 40, delta=70 * 4)

    def test_over_the_usual_time_is_only_slow(self):
        self.pr_with_run()
        self.make()
        for i in range(3):
            self.w.stats.add(work.job_key(REPO, run(), job(), "Build"), i, 300, "success", NOW - 9000 + i)
        r, j = self.verdict()
        self.assertEqual((r["group"], j["verdict"]["state"]), ("running", "slow"))
        step = next(s for s in j["steps"] if s["name"] == "Build")
        self.assertEqual((step["usualSeconds"], step["samples"], step["seconds"]), (300, 3, 59 * 60))

    def test_a_dead_process_is_stuck_after_a_moment(self):
        self.pr_with_run()
        self.make()
        dead = {**lease(), "alive": False}
        for _ in range(3):
            self.live.report(lease=dead)
            self.live.reports["TIDE-01"]["at"] = devwatch.now_iso_at(self.now)
            self.live.last_ok = devwatch.now_iso_at(self.now)
            state = self.one()["state"]
            self.now += 100
        self.assertEqual(state, "stuck")

    def test_no_runner_has_the_labels(self):
        self.pr_with_run(status="queued", started_at=None, steps=[])
        self.live.runners = {"Tidewater-Games": [runner(labels=("self-hosted", "light"))], REPO: []}
        r, j = self.verdict()
        self.assertEqual((r["state"], j["verdict"]["rule"]), ("stuck", "no-runner"))
        self.assertIn("unreal", j["verdict"]["why"])

    def test_missing_runner_list_is_unknown(self):
        self.pr_with_run(status="queued", started_at=None, steps=[])
        self.live.runners = {}
        self.assertEqual(self.one()["state"], "waiting")

    def test_a_free_runner_that_does_not_take_it(self):
        self.pr_with_run(status="queued", started_at=None, steps=[])
        self.live.runners["Tidewater-Games"] = [runner(busy=False)]
        self.make()
        self.assertEqual(self.one()["state"], "waiting")
        self.now += 200
        self.live.last_ok = devwatch.now_iso_at(self.now)
        r, j = self.verdict()
        self.assertEqual((r["state"], j["verdict"]["rule"]), ("stuck", "runner-idle"))

    def test_stale_github_proves_nothing_about_runners(self):
        self.pr_with_run(status="queued", started_at=None, steps=[])
        self.live.runners = {"Tidewater-Games": [], REPO: []}
        self.live.last_ok = at(30)
        r, j = self.verdict()
        self.assertEqual((r["state"], j["stale"]), ("waiting", 1800))
        self.assertIn("GitHub has not been read", self.view["partial"][0])

    def test_long_wait_needs_a_known_usual(self):
        self.pr_with_run(status="queued", started_at=None, steps=[])
        self.assertEqual(self.one()["state"], "waiting")
        for i in range(3):
            self.w.stats.add(work.job_key(REPO, run(), job(), workhist.WAIT), i, 60, "success", NOW - 9000 + i)
        r, j = self.verdict()
        self.assertEqual((r["state"], j["verdict"]["head"]), ("stuck", "Waiting far longer than usual"))

    def test_waiting_inside_a_running_job_for_the_machine(self):
        self.pr_with_run()
        self.live.report(lease={"purpose": "Harbor film", "since": at(20), "alive": True}, queue=[{"purpose": "PR check #12 (GitHub run 7)", "since": at(10)}])
        r, j = self.verdict()
        self.assertEqual((r["state"], j["facts"]["queue"]), ("waiting", {"holder": "Harbor film", "position": 1}))
        self.live.reports["TIDE-01"]["data"]["lease"]["alive"] = False
        self.assertEqual(self.one()["state"], "stuck")


class Rules(unittest.TestCase):
    """judge() alone: each rule with its evidence, and with that evidence unknown."""
    def says(self, **f):
        v = stuck.judge({"state": "running", **f})
        return v["state"], v["rule"]

    def test_running(self):
        base = {"log_age": 1200, "cpu": 0.01, "machine_cpu": 20, "alive": True}
        self.assertEqual(self.says(**base), ("stuck", "silent-and-idle"))
        for change, expect in (({"cpu": None}, "slow"), ({"log_age": None}, "running"), ({"machine_cpu": None}, "slow"), ({"log_age": 500}, "running"),
                               ({"quiet_limit": 3000}, "running"), ({"progress_age": 30}, "running"), ({"machine_cpu": 98}, "starved"),
                               ({"machine_cpu": 98, "alive": None}, "stuck"), ({"cpu_peak": 1.0}, "running"), ({"alive": False}, "stuck"),
                               ({"reporting": False}, "offline"), ({"runner_online": False}, "offline"), ({"elapsed": 9e5, "log_age": 5, "usual": 60}, "slow"),
                               ({"elapsed": 9e5, "log_age": 5}, "running"), ({"log_age": 5, "left": 50000}, "slow"), ({"log_age": 5, "left": 3000}, "running")):
            with self.subTest(change):
                self.assertEqual(self.says(**{**base, **change})[0], expect)

    def test_slow_names_a_full_machine(self):
        slow = {"state": "running", "elapsed": 3000, "usual": 1000}
        why = lambda **f: self.says(**slow, **f)  # noqa: E731
        self.assertNotIn("overloaded", stuck.judge({**slow, "machine_cpu": 60, "machine_memory": 70})["why"])
        got = stuck.judge({**slow, "machine_cpu": 96.6, "machine_memory": 93.2})
        self.assertTrue(got["why"].endswith("The machine is overloaded: its processor is 97% busy and 93% of the memory it can promise is taken."), got["why"])
        self.assertIn("93%", stuck.judge({**slow, "machine_memory": 93})["why"])
        self.assertEqual(why(machine_cpu=99)[0], "slow")

    def test_waiting(self):
        for f, expect in (({}, "waiting"), ({"runners_online": 0, "waited": 300}, "no-runner"), ({"runners_online": 0, "waited": 30}, "waiting"),
                          ({"runners_online": 0}, "waiting"), ({"idle_for": 400, "waited": 400}, "runner-idle"), ({"idle_for": 400}, "waiting"),
                          ({"holder": "film", "holder_alive": False}, "holder-gone"), ({"holder": "film", "holder_alive": None}, "waiting"),
                          ({"waited": 7200, "usual_wait": 60}, "long-wait"), ({"waited": 1700, "usual_wait": 60}, "waiting"), ({"waited": 7200}, "waiting"),
                          ({"waited": 90000, "usual_wait": 60, "normal_wait": True}, "normal-wait"),
                          ({"waited": 90000, "usual_wait": 60, "holder": "film", "holder_alive": True}, "normal-wait")):
            with self.subTest(f):
                self.assertEqual(self.says(state="waiting", **f)[1], expect)

    def test_a_reason_that_already_says_waiting_for(self):
        self.assertTrue(stuck.NORMAL_WAIT.search('Waiting for "harbor film" to finish'))
        v = stuck.judge({"state": "waiting", "waited": 9000, "usual_wait": 60, "normal_wait": True, "waiting_for": 'Waiting for "harbor film" to finish.'})
        self.assertEqual((v["state"], v["why"]), ("waiting", 'Waiting for "harbor film" to finish. 2 h 30 min so far.'))

    def test_the_evidence_holds_only_what_is_known(self):
        v = stuck.judge({"state": "running", "log_age": 1200})
        self.assertEqual(v["evidence"], {"log_age": 1200})
        self.assertNotIn(None, v["evidence"].values())
        self.assertIn("processor use", v["unknown"])


class Local(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir, self.logs = Path(self.tmp.name) / "jobs", Path(self.tmp.name) / "logs"
        self.logs.mkdir()
        self.alive = True

    def put(self, jid="film-1", source="studio", **over):
        d = {"v": 1, "id": jid, "source": source, "project": "Harbor", "title": "Film the harbor", "kind": "film", "machine": "TIDE-01", "state": "running",
             "startedAt": at(20), "updatedAt": at(0), "pid": 4321, "pidStartedAt": at(20), **over}
        (self.dir / source).mkdir(parents=True, exist_ok=True)
        (self.dir / source / f"{jid}.json").write_text(json.dumps(d), encoding="utf-8")

    def make(self, conf=None, **k):
        local_conf = {"dir": str(self.dir), "logFolders": [str(self.logs)]}
        if isinstance(conf, dict) and isinstance(conf.get("localJobs"), dict) and "quietFailures" in conf["localJobs"]:
            local_conf["quietFailures"] = conf["localJobs"]["quietFailures"]
        reader = localjobs.LocalJobs(local_conf, clock=lambda: self.now,
                                     alive=lambda pid, start: self.alive(pid, start) if callable(self.alive) else self.alive, host="TIDE-01",
                                     display=self.live.display, meter=SimpleNamespace(sample=lambda: None, tree=lambda pid: None, busiest=lambda **k: []))
        return super().make(conf=conf, local=reader, **k)

    def test_kinds_steps_log_and_progress(self):
        log = self.logs / "film.log"
        log.write_text("frame 1\nC:\\Users\\someone\\secret.txt\ntoken=abc123\nframe 2\n", encoding="utf-8")
        self.put(kind="underwater-basket-check", logPath=str(log), progress={"done": 40, "total": 100, "unit": "frames"}, artifacts=["D:/films/harbor.mp4"],
                 steps=[{"id": "load", "name": "Load", "state": "done", "started": at(20), "ended": at(18)}, {"id": "shoot", "name": "Shoot", "state": "running", "started": at(18)}])
        r = self.one()
        self.assertEqual((r["kind"], r["workKind"], r["project"], r["step"], r["machine"]), ("local", "underwater-basket-check", "Harbor", "Shoot", "Slipway"))
        j = self.w.job(r["id"])
        self.assertEqual(j["evidence"]["progress"], {"done": 40, "total": 100, "unit": "frames"})
        self.assertEqual(r["progress"], j["evidence"]["progress"])
        self.assertEqual((j["facts"]["artifacts"], [a["id"] for a in j["actions"]]), (["harbor.mp4"], []))
        self.assertEqual([(s["id"], s["hasLog"]) for s in j["steps"]], [("load", False), ("shoot", True)])
        self.assertEqual(self.w.job_log_tail(r["id"], "shoot", 3)["lines"], ["[a folder]", "token=[hidden]", "frame 2"])

    def test_shares_of_the_cpu_are_rows_too(self):
        self.assertIs(work.Work(self.live, conf={"localJobs": {"dir": str(self.dir)}}).local.shares, share.jobs)
        base = {"v": 1, "source": "cpu-share", "project": "Harbor", "kind": "batch", "lane": "light", "machine": "TIDE-01", "updatedAt": at(0),
                "queuedAt": at(300), "pid": 5, "pidStartedAt": at(300)}
        jobs = [{**base, "id": "a", "title": "Renders", "state": "running", "startedAt": at(290),
                 "steps": [{"id": "share", "name": "4 of 5 background threads", "state": "running", "started": at(290)}]},
                {**base, "id": "b", "title": "Tides", "state": "waiting", "waitingFor": {"reason": "2 free threads, behind Renders (4)", "position": 1, "since": at(300)}}]
        self.make()
        self.w.local.shares = lambda now, kept: jobs
        rows = {r["title"]: r for r in self.rows()}
        self.assertEqual({t: (r["state"], r["step"], r["group"]) for t, r in rows.items()},
                         {"Renders": ("running", "4 of 5 background threads", "running"), "Tides": ("waiting", "2 free threads, behind Renders (4)", "waiting")})

    def test_a_state_file_outlives_its_process(self):
        self.put()
        self.alive = False
        self.assertEqual(self.one()["state"], "stuck")

    def test_stale_file_is_not_reporting(self):
        self.put(updatedAt=at(5))
        self.alive = None
        r = self.one()
        self.assertEqual((r["state"], r["note"], r["group"]), ("offline", "Not reporting", "attention"))

    def test_a_started_job_that_waits_is_waiting(self):
        self.put(waitingFor={"reason": "a game to close", "since": at(300)})
        r = self.one()
        self.assertEqual((r["state"], r["waitingFor"], r["health"]), ("waiting", "a game to close", "waiting"))

    def test_a_remote_job_says_how_long_it_may_be_silent(self):
        for lane, age, state in (("remote", 18, "running"), ("remote", 200, "running"), ("remote", 800, "offline"), ("light", 18, "offline")):
            with self.subTest(lane=lane, age=age):
                self.put(lane=lane, machine="Elsewhere", quietLimitSeconds=1200, updatedAt=at(age))
                self.now += 10     # past the reader's own pause between looks
                self.assertEqual(self.one()["state"], state)

    def test_a_reason_never_says_waiting_for_twice(self):
        self.put(waitingFor={"reason": 'Waiting for "Film the harbor" to finish.', "since": at(300)})
        self.assertEqual(self.one()["waitingFor"], '"Film the harbor" to finish')   # the screens add their own "for"

    def test_why_it_is_on_its_machine(self):
        self.put(state="waiting", waitingFor={"reason": "a free PC"}, machineWhy="It stays on Slipway: D:\\Harbor\\film is only there\n" + "x" * 400)
        rid = self.one()["id"]
        why = self.w.job(rid)["facts"]["why"]
        self.assertTrue(why.startswith("It stays on Slipway: [a folder]"), why)
        self.assertLessEqual(len(why), 200)

    def test_waiting_behind_a_job_is_normal_until_that_job_is_dead(self):
        self.put()
        self.put("sim-1", title="Simulate tides", state="waiting", startedAt=None, pid=99, waitingFor={"reason": "behind Film the harbor", "holder": "film-1", "position": 1, "since": at(400)})
        self.assertEqual({r["title"]: r["state"] for r in self.rows()}, {"Film the harbor": "running", "Simulate tides": "waiting"})
        self.alive = lambda pid, start: pid == 99
        self.now += 10
        self.assertEqual({r["title"]: r["state"] for r in self.rows()}, {"Film the harbor": "stuck", "Simulate tides": "stuck"})

    def test_bad_files_never_hide_the_rest(self):
        self.put()
        for name, text in (("broken", "{"), ("wrong", '{"v":1,"id":"other"}'), ("big", " " * 70000), ("deep", "[" * 60000)):
            (self.dir / "studio" / f"{name}.json").write_text(text, encoding="utf-8")
        self.assertEqual(self.one()["title"], "Film the harbor")
        self.assertEqual(len(self.view["partial"]), 4)

    def test_a_local_job_that_is_a_github_run_is_one_row(self):
        self.pr_with_run()
        self.put(githubRun={"repo": REPO, "id": 7})
        r = self.one()
        self.assertEqual((r["kind"], r["pr"]), ("pr", 12))
        self.assertIn("Film the harbor", [s["name"] for s in self.w.job(r["id"])["steps"]])

    def test_a_machine_reservation_for_a_local_job_is_not_a_second_row(self):
        self.put()
        r = self.one({"machines": [{"name": "Slipway", "host": "TIDE-01", "online": True, "last_report": at(0),
                                    "activities": [{"title": "Film the harbor", "since": at(20), "reservation_holder": True, "alive": True}]}]})
        self.assertEqual(r["kind"], "local")

    def not_run(self, jid, ended=60.0, **over):
        self.put(jid, **{"title": f"Film {jid}", "state": "failed", "startedAt": None, "queuedAt": at(200), "endedAt": at(ended), "updatedAt": at(0), "pid": None,
                         "pidStartedAt": None, "verdict": "The queue script failed", "exitCode": 99, **over})
        self.now += 10

    def test_what_never_started_is_not_run_and_one_cause_is_one_row(self):
        self.not_run("a", 60)
        r = self.one()
        self.assertEqual((r["state"], r["group"], r["title"]), ("notrun", "attention", "Film a"))
        j = self.w.job(r["id"])
        self.assertEqual((j["verdict"]["head"], j["verdict"]["why"], j["failures"]), ("Not run", "It never started: The queue script failed", []))
        for jid, ended, over in (("b", 59, {}), ("c", 56, {}), ("late", 30, {}), ("other", 60, {"verdict": "No disk space"}), ("ran", 60, {"startedAt": at(70)}),
                                 ("unsure", 60, {"queuedAt": None})):
            self.not_run(jid, ended, **over)
        got = {x["title"]: x["state"] for x in self.rows()}
        self.assertEqual(got, {"3 jobs did not start: The queue script failed": "notrun", "Film late": "notrun", "Film other": "notrun", "Film ran": "failed", "Film unsure": "failed"})
        self.assertEqual([x["state"] for x in self.view["jobs"]][:2], ["failed", "failed"])      # what really failed comes first
        j = self.w.job(r["id"])      # a member's own id opens the row it is in
        self.assertEqual(j["verdict"]["why"], "These 3 jobs never started: The queue script failed")
        self.assertEqual([(s["name"], s["state"], s["seconds"]) for s in j["steps"]], [(f"Film {x}", "notrun", None) for x in "abc"])
        self.assertEqual([a["label"] for a in j["actions"]], ["Mark all 3 as handled", "Handled: replaced", "Handled: withdrawn"])

    def test_put_in_line_again_is_no_news_also_when_withdrawn(self):
        for state, extra in (("done", {"startedAt": at(20)}), ("cancelled", {}), ("waiting", {"endedAt": None})):
            with self.subTest(state=state):
                self.not_run("a")
                self.not_run("a2", 10, title="Film a", state=state, queuedAt=at(30), **extra)
                self.assertEqual({r["group"] for r in self.rows()} & {"attention"}, set())
        self.not_run("a2", 90, title="Film a", state="cancelled", queuedAt=at(300))      # withdrawn before: says nothing about this one
        self.assertIn("attention", {r["group"] for r in self.rows()})
        self.not_run("a", startedAt=at(65))      # it ran and failed: only a later result replaces that
        self.not_run("a2", 10, title="Film a", state="cancelled", queuedAt=at(30))
        self.assertIn(("failed", "attention"), {(r["state"], r["group"]) for r in self.rows()})

    def test_handled_hides_only_what_was_seen(self):
        for jid in "ab":
            self.not_run(jid)
        self.make(state=self.tmp.name)
        r = self.one()
        self.not_run("c")
        self.rows()
        with self.assertRaises(ValueError):      # a third failed since the page was read
            self.w.handle(self.view["jobs"][0]["id"], r["marks"])
        r = self.one()
        self.assertEqual(self.w.handle(r["id"], r["marks"], why=" replaced\n")["count"], 3)
        self.make(state=self.tmp.name)            # kept in the state folder
        r = self.one()
        self.assertEqual((r["group"], r["state"], r["handledWhy"], bool(r["handled"])), ("done", "notrun", "replaced", True))      # never shown as passed
        self.assertEqual([a["id"] for a in self.w.job(r["id"])["actions"]], ["handled"])
        self.not_run("d")
        self.assertEqual({(x["title"], x["group"]) for x in self.rows()}, {("Film d", "attention"), (r["title"], "done")})
        self.not_run("a", 5)                       # the same job fails anew
        self.assertEqual({(x["title"], x["group"]) for x in self.rows()} & {("Film a", "attention")}, {("Film a", "attention")})
        done = next(x for x in self.rows() if x["group"] == "done")
        self.w.handle(done["id"], done["marks"], undo=True)
        self.assertEqual({x["group"] for x in self.rows()}, {"attention"})
        for wid, marks in (("nope", ""), (done["id"], ""), (done["id"], "x")):
            with self.assertRaises(ValueError):
                self.w.handle(wid, marks)

    def test_a_summary_project_keeps_the_reason_to_itself(self):
        for jid in "ab":
            self.not_run(jid, source="lantern", project="Lantern", verdict="PRIVATE-VERDICT")
        self.make(conf={"detail": {"Lantern": "summary"}})
        r = self.one()
        self.assertEqual((r["title"], r["state"], r["group"]), ("2 jobs did not start", "notrun", "attention"))
        self.assertRegex(r["marks"], r"^[0-9a-f]{16}$")      # a digest, never the source, ids or verdict
        marks = r["marks"]
        for word in ("PRIVATE", "lantern", "film", "/"):
            self.assertNotIn(word, marks)
        self.assertNotIn("PRIVATE", json.dumps([self.view, self.w.job(r["id"])]))
        done = self.w.handle(r["id"], r["marks"])
        self.assertNotIn("PRIVATE", json.dumps(done))
        r = self.one()
        self.assertEqual((r["group"], r["state"], bool(r["handled"]), r["marks"]), ("done", "notrun", True, marks))
        j = self.w.job(r["id"])
        self.assertEqual((j["actions"][0]["id"], j["actions"][0]["label"], j["steps"]), ("handled", "Show it under Needs attention again", []))
        self.assertNotIn("PRIVATE", json.dumps([self.view, j]))
        self.w.handle(r["id"], r["marks"], undo=True)
        r = self.one()
        self.assertEqual((r["group"], r["state"], bool(r["handled"])), ("attention", "notrun", False))

    def test_quiet_failures_default_keeps_failed_attempts_in_attention(self):
        self.put("f", title="Failed one", state="failed", startedAt=at(20), endedAt=at(1), updatedAt=at(0), exitCode=3)
        self.not_run("n", ended=2, title="Not run one", exitCode=7)
        self.make()
        got = {r["title"]: (r["group"], r["state"]) for r in self.rows()}
        self.assertEqual(got, {"Failed one": ("attention", "failed"), "Not run one": ("attention", "notrun")})

    def test_a_quiet_source_puts_failed_and_not_run_under_done(self):
        self.put("f", title="Failed one", state="failed", startedAt=at(20), endedAt=at(1), updatedAt=at(0), exitCode=3)
        self.not_run("n", ended=2, title="Not run one", exitCode=7)
        self.make(conf={"localJobs": {"quietFailures": ["studio"]}})
        rows = self.rows()
        got = {r["title"]: (r["group"], r["state"], r["marks"]) for r in rows}
        self.assertEqual(got, {"Failed one": ("done", "failed", None), "Not run one": ("done", "notrun", None)})
        facts = {r["title"]: self.w.job(r["id"])["facts"] for r in rows}
        self.assertEqual((facts["Failed one"]["exitCode"], facts["Not run one"]["exitCode"]), (3, 7))
        self.assertEqual([a["id"] for a in self.w.job(next(r for r in rows if r["title"] == "Failed one")["id"])["actions"]], [])

    def test_a_quiet_source_stuck_and_not_reporting_still_need_attention(self):
        self.put("s", title="Stuck one", state="running", startedAt=at(20), updatedAt=at(0), pid=11)
        self.put("o", title="Silent one", state="running", startedAt=at(20), updatedAt=at(5), pid=12)
        self.alive = lambda pid, start: pid != 11
        self.make(conf={"localJobs": {"quietFailures": ["studio"]}})
        got = {r["title"]: (r["group"], r["state"]) for r in self.rows()}
        self.assertEqual(got, {"Stuck one": ("attention", "stuck"), "Silent one": ("attention", "offline")})

    def test_a_quiet_source_starved_still_needs_attention(self):
        self.live.report(host="TIDE-01", stats={"cpu": 98})
        self.make(conf={"localJobs": {"quietFailures": ["studio"]}})
        for _ in range(17):
            self.w.watch.use(("local", "studio", "starved"), 0.05)
            self.w.watch.use(("machine", "tide-01"), 98.0)
            self.now += 15
        stamp = datetime.fromtimestamp(self.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.put("starved", title="Starved one", state="running", startedAt=at(20), updatedAt=stamp)
        self.live.reports["TIDE-01"]["at"] = stamp
        r = self.one()
        self.assertEqual((r["group"], r["state"], r["health"]), ("attention", "running", "starved"))

    def test_quiet_not_run_jobs_are_grouped_and_stay_in_done(self):
        for jid in "abc":
            self.not_run(jid, ended=60 - "abc".index(jid))
        self.make(conf={"localJobs": {"quietFailures": ["studio"]}})
        r = self.one()
        self.assertEqual((r["title"], r["group"], r["state"], r["marks"]), ("3 jobs did not start: The queue script failed", "done", "notrun", None))

    def test_needs_person_keeps_a_quiet_failed_or_not_run_job_in_attention(self):
        self.put("f", title="Failed one", state="failed", startedAt=at(20), endedAt=at(1), updatedAt=at(0), needsPerson=True)
        self.not_run("n", ended=2, title="Not run one", needsPerson=True)
        self.make(conf={"localJobs": {"quietFailures": ["studio"]}})
        got = {r["title"]: (r["group"], r["state"]) for r in self.rows()}
        self.assertEqual(got, {"Failed one": ("attention", "failed"), "Not run one": ("attention", "notrun")})

    def test_needs_person_must_be_true_and_keeps_quiet_not_run_groups_apart(self):
        for jid in "ab":
            self.not_run(jid, ended=60, needsPerson="true")
        for jid in "cd":
            self.not_run(jid, ended=60, title=f"Person {jid}", needsPerson=True)
        self.make(conf={"localJobs": {"quietFailures": ["studio"]}})
        got = sorted((r["title"], r["group"], r["state"]) for r in self.rows())
        self.assertEqual(got, [("2 jobs did not start: The queue script failed", "attention", "notrun"),
                               ("2 jobs did not start: The queue script failed", "done", "notrun")])

    def test_times_are_remembered(self):
        for i in range(3):
            self.put(f"old-{i}", state="done", startedAt=at(100 + i), endedAt=at(85 + i))
        self.make()
        self.w.observe()
        self.put()
        self.now += 5
        r = next(r for r in self.rows() if r["state"] == "running")
        j = self.w.job(r["id"])
        self.assertEqual((j["typicalSeconds"], [x["result"] for x in j["runs"]]), (900, ["success"] * 3))
        self.assertEqual(j["verdict"]["state"], "running")

    def test_a_summary_source_sends_nothing_else(self):
        log = self.logs / "film.log"
        log.write_text("PRIVATE-LINE\n", encoding="utf-8")
        self.put(source="lantern", project="Lantern", title="Build the PRIVATE-NAME place with a very long description of everything that is in it, on and on and on", version="1.2",
                 requestedBy="PRIVATE-PERSON", branch="PRIVATE-BRANCH", logPath=str(log), artifacts=["PRIVATE.rbxl"], verdict="PRIVATE-VERDICT", machineWhy="PRIVATE-WHY",
                 progress={"done": 1, "total": 2, "unit": "PRIVATE-UNIT"},
                 waitingFor={"reason": "PRIVATE-REASON"}, steps=[{"id": "a", "name": "PRIVATE-STEP", "state": "running"}])
        (self.dir / "lantern" / "PRIVATE-FILE.json").write_text("{", encoding="utf-8")
        self.make(conf={"detail": {"Lantern": "summary"}})
        r = self.one()
        self.assertEqual((r["project"], r["state"], r["version"], r["machine"], r["workKind"], r["detail"]), ("Lantern", "waiting", "1.2", "Slipway", "film", "summary"))
        self.assertLessEqual(len(r["title"]), 80)
        j = self.w.job(r["id"])
        text = json.dumps([self.view, j]).replace("PRIVATE-NAME", "")       # the short title is meant to show
        self.assertNotIn("PRIVATE", text)
        self.assertEqual((j["actions"], j["steps"]), ([], []))
        for step in ("", "a", "log"):
            with self.assertRaises(work.Unknown):
                self.w.job_log_tail(r["id"], step)


class Detail(Base):
    def test_stages_keep_their_times_across_a_restart(self):
        self.pr_with_run()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            self.make(state=d)
            for stage, start in (("Compile", 58), ("Run specs", 30)):
                self.live.report(activities=[{"kind": "pr-phase", "title": f"{REPO}@7/1", "detail": stage, "since": at(start)}])
                self.w.observe()
            self.w.stop()
            self.make(state=d)
            r = self.one()
            self.assertEqual(r["step"], "Run specs")
            kids = [s for s in self.w.job(r["id"])["steps"] if s["parent"]]
            self.assertEqual([(s["name"], s["state"], s["seconds"], s["parent"]) for s in kids],
                             [("Compile", "done", 28 * 60, "j70-s2"), ("Run specs", "running", 30 * 60, "j70-s2")])

    def test_facts_and_history(self):
        self.pr_with_run()
        self.make()
        for i in range(4):
            self.w.stats.add(work.job_key(REPO, run(), job()), i, 4800, "success", NOW - 9000 + i, 100 + i)
        j = self.w.job(self.one()["id"])
        self.assertEqual((j["facts"]["runner"], j["facts"]["machine"], j["facts"]["queuedSeconds"], j["facts"]["commit"]), ("TIDE-01-build", "Slipway", 120, "a" * 40))
        self.assertEqual((j["typicalSeconds"], j["evidence"]["etaSeconds"], len(j["runs"])), (4800, 1200, 4))
        self.assertEqual(j["runs"][0]["url"], f"https://github.com/{REPO}/actions/runs/100")
        self.assertEqual(self.live.gh.asked, [])

    def test_steps_and_failures_are_asked_once_when_opened(self):
        self.live.prs = {REPO: [pull()]}
        self.live.runs = {REPO: [run(status="completed", conclusion="failure")]}
        self.live.checks = {(REPO, "a" * 40): [{"id": 70, "name": "Compile and test", "status": "completed", "conclusion": "failure", "completed_at": at(5),
                                                "html_url": f"https://github.com/{REPO}/actions/runs/7/job/70"}]}
        done = job(status="completed", conclusion="failure", completed_at=at(5), steps=[
            {"number": 2, "name": "Build", "status": "completed", "conclusion": "failure", "started_at": at(59), "completed_at": at(5)}])
        self.live.gh.answers = {f"repos/{REPO}/actions/runs/7/attempts/1/jobs": {"jobs": [done]},
                                f"repos/{REPO}/check-runs/70/annotations": [{"title": "Boat sinks", "message": "expected 1, got 0\ntoken=abc", "annotation_level": "failure"}]}
        r = self.one()
        self.assertEqual(self.live.gh.asked, [])              # the list never asks
        for _ in range(3):
            j = self.w.job(r["id"])
        self.assertEqual(len(self.live.gh.asked), 2)
        self.assertEqual(j["failures"], [{"name": "Boat sinks", "message": "expected 1, got 0 token=[hidden]"}])
        self.assertEqual([(s["name"], s["state"], s["hasLog"]) for s in j["steps"]], [("Build", "failed", True)])
        rerun = j["actions"][0]
        self.assertEqual((rerun["id"], rerun["enabled"], rerun["call"]["data"]), ("rerun-7", True, {"repo": REPO, "id": 7, "failed": True}))
        self.assertFalse(self.w.job(r["id"], may_act=False)["actions"][0]["enabled"])

    def test_nothing_is_asked_when_calls_run_low_or_github_fails(self):
        self.live.prs, self.live.runs = {REPO: [pull()]}, {REPO: [run(status="completed", conclusion="success")]}
        r = self.one()
        self.live.gh.remaining = 100
        self.assertIn("could not be read", self.w.job(r["id"])["partial"][0])
        self.assertEqual(self.live.gh.asked, [])
        self.live.gh.remaining = 4000
        self.w.job(r["id"])
        self.w.job(r["id"])
        self.assertEqual(len(self.live.gh.asked), 1)          # a failed read is not repeated at once

    def test_detail_requests_are_limited(self):
        self.live.runs = {REPO: [run(i, "completed", conclusion="success", event="push", head_branch=f"b{i}", pull_requests=[]) for i in range(1, 60)]}
        for r in self.rows():
            self.w.job(r["id"])
        self.assertEqual(len(self.live.gh.asked), work.DETAIL_PER_MINUTE)

    def test_partial_github_failure_keeps_the_rest(self):
        self.pr_with_run()
        self.live.partial_jobs, self.live.stale_counts, self.live.error = {REPO: {(7, 1)}}, {REPO: at(12)}, "Tidewater-Games/Harbor: HTTP 502"
        r = self.one()
        j = self.w.job(r["id"])
        self.assertEqual((r["stale"], j["stale"]), (720, 720))
        self.assertTrue(any("could not all be read" in p for p in j["partial"]))
        self.assertIn("502", self.view["partial"][0])

    def test_unknown_ids(self):
        self.pr_with_run()
        r = self.one()
        for bad in ("", "pr-0000000000000000", "../../state.json", "pr-" + "0" * 400, r["id"] + "/..", None, 7, r["id"].upper()):
            with self.assertRaises(work.Unknown):
                self.w.job(bad)
        for step in ("nope", "../x", "j70-s99", "j" * 500, "j70-s2;dir"):
            with self.assertRaises(work.Unknown):
                self.w.job_log_tail(r["id"], step)
        self.assertEqual(self.live.gh.asked, [])

    def test_hostile_and_very_long_text(self):
        nasty = "\x1b[31m<script>alert(1)</script>\u202e\x00 C:\\Users\\me\\x ghp_" + "a" * 40 + " " + "long " * 5000
        self.pr_with_run()
        self.live.prs = {REPO: [pull(title=nasty, html_url="javascript:alert(1)")]}
        self.live.jobs = {7: [job(name=nasty, steps=[{"number": 1, "name": nasty, "status": "in_progress", "started_at": "not a time"}])]}
        r = self.one({"agents": [{"agent": nasty, "source": "heartbeat", "repo": REPO, "number": 12, "branch": "agent/boats", "title": nasty, "state": "Working", "step": nasty, "since": nasty, "last": None}]})
        text = json.dumps(self.w.job(r["id"]))
        for bad in ("\\u001b", "\\u202e", "\\u0000", "Users", "ghp_", "javascript:"):
            self.assertNotIn(bad, text)
        self.assertIsNone(r["url"])
        self.assertLessEqual(len(r["title"]), 200)
        self.assertLess(len(text), 8000)

    def test_log_of_a_finished_step_is_limited_and_clean(self):
        class Body:
            def __init__(self):
                self.lines = [f"{at(58)[:-1]}.123Z line {i} password=hunter2\r\n".encode() for i in range(3000)]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def readline(self, n):
                return self.lines.pop(0) if self.lines else b""
        opened = []
        self.live.runs = {REPO: [run(event="push", head_branch="main", pull_requests=[], status="completed", conclusion="failure")]}
        self.live.jobs = {7: [job(status="completed", conclusion="failure", completed_at=at(5), steps=[
            {"number": 2, "name": "Build", "status": "completed", "conclusion": "failure", "started_at": at(59), "completed_at": at(5)}])]}
        self.make()
        self.w.logs.fetch = lambda client, repo, jid: opened.append((repo, jid)) or Body()
        r = self.one()
        got = self.w.job_log_tail(r["id"], "j70-s2", 10 ** 6)
        self.assertEqual((len(got["lines"]), got["truncated"], got["source"], got["lines"][-1]), (runlog.STEP_LINES, True, "github", "line 2999 password=[hidden]"))
        self.assertEqual(len(self.w.job_log_tail(r["id"], "", 5)["lines"]), 5)
        self.assertEqual(opened, [(REPO, 70)])                # one download serves both

    def test_a_running_job_says_why_it_has_no_log(self):
        self.pr_with_run()
        r = self.one()
        got = self.w.job_log_tail(r["id"], "j70-s2")
        self.assertEqual((got["lines"], got["whyNot"]), ([], "GitHub gives a job's log only when the job has ended."))


class Routes(Base):
    def test_routing_says_only_what_is_known(self):
        self.live.runners["Tidewater-Games"] = [runner(), runner("QUAY-build", online=False), runner("PIER-build", labels=("self-hosted", "light"))]
        self.live.rows = [(REPO, "Compile and test", "self-hosted,unreal", "TIDE-01-build", NOW - 600), (REPO, "Lint", "self-hosted,light", "PIER-build", NOW - 700),
                          (REPO, "Docs", "ubuntu-latest", "GitHub Actions 3", NOW - 800), ("Else/Where", "X", "a", "b", NOW)]
        self.make()
        got = {r["job"]: r for r in self.w.routes()}
        self.assertEqual(set(got), {"Compile and test", "Lint", "Docs"})
        self.assertEqual(got["Compile and test"]["order"], ["Slipway", "QUAY"])
        self.assertEqual(got["Compile and test"]["last"]["why"], "GitHub chose a free runner with these labels: unreal")
        self.assertEqual(got["Lint"]["last"]["why"], "The only machine with these labels: light")
        self.assertTrue(all(r["editable"] is False for r in got.values()))


class Speed(Base):
    def test_500_jobs_under_100_ms(self):
        n = 500
        self.live.prs = {REPO: [pull(i, f"agent/b{i}", f"{i:040x}") for i in range(1, n + 1)]}
        self.live.runs = {REPO: [run(10000 + i, head_branch=f"agent/b{i}", head_sha=f"{i:040x}", pull_requests=[{"number": i}]) for i in range(1, n + 1)]}
        self.live.jobs = {10000 + i: [job(20000 + i, "queued" if i % 2 else "in_progress")] for i in range(1, n + 1)}
        self.live.checks = {(REPO, f"{i:040x}"): [{"id": i, "name": "Test", "status": "in_progress", "started_at": at(3)}] for i in range(1, n + 1)}
        self.live.runners["Tidewater-Games"] = [runner(f"TIDE-{i}-build") for i in range(12)]
        self.assertEqual(len(self.rows()), n)
        times = []
        for _ in range(7):
            start = time.perf_counter()
            self.rows()
            times.append(time.perf_counter() - start)
        self.assertLess(min(times), 0.1)


class Fixture(unittest.TestCase):
    """fixtures/work.json is what the page is tested against: it must keep the shape the code really gives."""
    @staticmethod
    def shape(v):
        return {k: Fixture.shape(x) if isinstance(x, dict) and k in ("verdict", "evidence", "facts") else None for k, x in v.items()}

    def test_the_fixture_has_the_shape_of_the_code(self):
        f = json.loads(FIXTURE.read_text(encoding="utf-8"))
        t = Detail("test_facts_and_history")
        t.setUp()
        t.pr_with_run()
        row = t.one()
        self.assertEqual(set(f["work"]), set(t.view))
        for r in f["work"]["jobs"]:
            self.assertEqual(set(r) - {"detail"} | {"progress", "marks", "handled", "handledWhy"}, set(row), r["title"])      # a field added later may be missing there
            self.assertIn(r["group"], work.GROUPS)
            self.assertRegex(r["id"], work.ID)
        self.assertEqual({r["group"] for r in f["work"]["jobs"]}, set(work.GROUPS))
        f["jobs"] = {k: {"progress": None, "marks": None, "handled": None, "handledWhy": None, **j} for k, j in f["jobs"].items()}
        full = t.w.job(row["id"])
        for j in f["jobs"].values():
            self.assertEqual(self.shape(j), self.shape(full), j["title"])
            for step in j["steps"]:      # some jobs report none
                self.assertTrue({"id", "name", "state", "parent", "started", "seconds", "usualSeconds", "samples", "hasLog"} <= set(step))
        self.assertEqual(set(f["log"]), set(t.w.job_log_tail(row["id"], "j70-s2")))
        self.assertEqual([r["id"] for r in f["work"]["jobs"]], [r["id"] for r in sorted(f["work"]["jobs"], key=lambda r: work.GROUPS.index(r["group"]))])


if __name__ == "__main__":
    unittest.main()

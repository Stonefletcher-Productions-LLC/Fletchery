"""The job endpoints on the real local server (portal.py), and projects that show only a summary: nothing about them may
leave through any endpoint, old or new. The feed's tables are filled by hand; GitHub is never asked."""
import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import devwatch  # noqa: E402
import test_portal  # noqa: E402
from test_portal import HOSTNAME, STATUS, USER  # noqa: E402

REPO, HIDDEN = "example/harbor", "example/lantern"
PHONE = {"Host": HOSTNAME, "Tailscale-User-Login": USER}


def at(minutes):
    return devwatch.now_iso_at(time.time() - minutes * 60)


class Base(unittest.TestCase):
    """test_portal's server, without running its tests again."""
    extra: dict = {}
    setUpServer, tearDown, ask = test_portal.Served.setUp, test_portal.Served.tearDown, test_portal.Served.ask

    def setUp(self):
        start = test_portal.portal.Portal.start

        def quiet(portal):         # the memory thread is tested in test_work.py; here it would only add timing
            portal.work.start = lambda: None
            start(portal)
        test_portal.portal.Portal.start = quiet
        try:
            self.setUpServer()
        finally:
            test_portal.portal.Portal.start = start
        self.p.live.gh = self.p.work.logs.client = self
        self.remaining, self.wait_until, self.calls_free, self.free = 0, 0, 0, 0      # as GitHub's client: no calls left
        self.fill()

    def get(self, path):
        raise AssertionError("GitHub was asked: " + path)

    def fill(self):
        live = self.p.live
        live.repos = [{"full_name": r, "owner": "example", "org": False, "url": f"https://github.com/{r}"} for r in (REPO, HIDDEN)]
        live.last_ok = at(0)
        for i, (repo, word) in enumerate(((REPO, "OPEN"), (HIDDEN, "PRIVATE"))):
            sha = str(i) * 40
            live.prs[repo] = [{"number": 5 + i, "title": f"{word}-TITLE", "html_url": f"https://github.com/{repo}/pull/{5 + i}", "updated_at": at(3), "labels": [],
                               "head": {"ref": f"claude/{word}-BRANCH", "sha": sha}, "base": {"ref": "main"}, "user": {"login": f"{word}-PERSON"}}]
            live.runs[repo] = [{"id": 70 + i, "name": f"{word}-CHECK", "path": "x/check.yml", "status": "in_progress", "event": "pull_request", "head_branch": f"claude/{word}-BRANCH",
                                "head_sha": sha, "created_at": at(9), "run_started_at": at(9), "updated_at": at(1), "pull_requests": [{"number": 5 + i}],
                                "html_url": f"https://github.com/{repo}/actions/runs/{70 + i}"}]
            live.jobs[70 + i] = [{"id": 700 + i, "name": f"{word}-JOB", "status": "in_progress", "runner_name": f"TIDE-0{i}", "labels": ["self-hosted"], "created_at": at(9),
                                  "started_at": at(8), "steps": [{"number": 1, "name": f"{word}-STEP", "status": "in_progress", "started_at": at(8)}]}]
            live.pushes[repo] = [{"branch": f"claude/{word}-PUSH", "at": at(4), "actor": f"{word}-PERSON"}]
            live.store.runs(repo, [{**live.runs[repo][0], "status": "completed", "conclusion": "failure"}])
            live.store.jobs(repo, live.runs[repo][0], [{**live.jobs[70 + i][0], "status": "completed", "conclusion": "failure", "completed_at": at(1)}])
        live.report("tide", {"host": "TIDE-01", "lease": {"purpose": "Lantern PRIVATE-WORK", "since": at(5), "alive": True},
                             "activities": [{"title": "example/lantern PRIVATE-ACTIVITY", "kind": "working", "detail": "PRIVATE-DETAIL", "since": at(5)}],
                             "sessions": [{"id": "s1", "name": "Lantern PRIVATE-THREAD", "status": "busy", "since": at(5)}]})

    def body(self, path, headers=None, port=None, code=200):
        got = self.ask(path, headers, port=port)
        self.assertEqual(got[0], code, (path, got[1][:300]))
        return json.loads(got[1])

    def row(self, pr):
        return next(r for r in self.body("/api/v2/state", port=self.desk)["work"]["jobs"] if r["pr"] == pr)


class Endpoints(Base):
    def test_list_job_and_log(self):
        s = self.body("/api/live", PHONE)
        self.assertEqual(s["work"]["v"], 1)
        self.assertIsInstance(s["routing"], list)
        r = self.row(5)
        for headers, port in ((PHONE, self.port), ({}, self.desk)):
            j = self.body(f"/api/v2/job/{r['id']}", headers, port)
            self.assertEqual((j["title"], [x["name"] for x in j["steps"]]), ("OPEN-TITLE", ["OPEN-STEP"]))
            log = self.body(f"/api/v2/job/{r['id']}/log?step=j700-s1&lines=20", headers, port)
            self.assertEqual((log["lines"], log["source"]), ([], "github"))
            self.assertTrue(log["whyNot"])

    def test_the_same_checks_as_every_other_page(self):
        path = f"/api/v2/job/{self.row(5)['id']}"
        for p in (path, path + "/log"):
            for headers in ({"Host": "other.example"}, {"Host": HOSTNAME}, {**PHONE, "Tailscale-User-Login": "x@example.com"}):
                self.assertEqual(self.ask(p, headers)[0], 403)
            self.assertEqual(self.ask(p, {**PHONE, "Origin": f"https://{HOSTNAME}", "Content-Type": "application/json"}, b"{}", "POST")[0], 404)

    def test_marking_as_handled_has_the_checks_of_every_control(self):
        calls = []
        self.p.actions["/api/alerts/handled"] = lambda d: calls.append(d) or {"ok": True}
        body, path = json.dumps({"id": "x", "marks": "y"}).encode(), "/api/alerts/handled"
        good = {**PHONE, "Origin": f"https://{HOSTNAME}", "Content-Type": "application/json"}
        for bad in ({**good, "Origin": "https://other.example"}, {**good, "Tailscale-User-Login": "x@example.com"}):
            self.assertEqual(self.ask(path, bad, body, "POST")[0], 403)
        self.p.controls = False
        self.assertEqual(self.ask(path, good, body, "POST")[0], 403)
        self.assertEqual(calls, [])

    def test_unknown_ids_steps_and_numbers(self):
        rid = self.row(5)["id"]
        for path in ("/api/v2/job/", "/api/v2/job/pr-0000000000000000", "/api/v2/job/..%2f..%2fstate.json", f"/api/v2/job/{rid}/x", f"/api/v2/job/{rid}/log/../..",
                     f"/api/v2/job/{rid}/log?step=nope", f"/api/v2/job/{rid}/log?step=..%2f..%2fx", "/api/v2/job/" + "a" * 5000):
            self.assertEqual(self.ask(path, PHONE)[0], 404, path)
        for lines in ("0", "-1", "x", "1e9", "9" * 50):
            self.assertEqual(self.ask(f"/api/v2/job/{rid}/log?lines={lines}", PHONE)[0], 400, lines)

    def test_a_broken_work_list_keeps_the_rest_of_live(self):
        self.p.work.view = lambda snapshot: 1 / 0
        s = self.body("/api/live", PHONE)
        self.assertIsNone(s["work"])
        self.assertTrue(s["prs"])

    def test_is_the_sign_in_good(self):
        for error, last_ok, want in (("", at(1), True), ("", "", None), ("example/harbor: timed out", at(1), True), ("401 Bad credentials", at(1), False),
                                     ("example/harbor: 401 Requires authentication", "", False), ("example/harbor-401: 500", "", None),
                                     ("gh: To get started, please run: gh auth login", "", False)):
            self.p.live.error, self.p.live.last_ok = error, last_ok
            self.p._live_cache = (0.0, b"")
            self.assertIs(self.body("/api/live", PHONE)["fresh"]["signed_in"], want, error)

    def test_what_a_machine_does_names_its_project(self):
        self.p.live.report("tide", {"host": "TIDE-01", "lease": {"purpose": "Harbor film", "since": at(5), "alive": True},
                                    "queue": [{"purpose": "PR check #5 (GitHub run 70)", "since": at(2)}]})
        s = self.body("/api/live", PHONE)
        self.assertEqual([(x["project"], x["why"]) for x in s["queue"]["holds"]], [("harbor", "Behind Harbor film")])

    def test_notifications_name_the_job(self):
        alert = {"notify": True, "kind": "stuck", "title": "Slow", "detail": "", "since": at(9), "repo": REPO, "fired": 1, "group": REPO, "snoozed_until": None}
        real = self.p.live.snapshot
        self.p.live.snapshot = lambda: {**real(), "alerts": {"firing": [{**alert, "key": f"step:{REPO}:70:x"}, {**alert, "key": "gone:1"}], "pending": [],
                                                             "cleared": [{**alert, "key": f"automerge:{REPO}:5", "cleared": 1}]}}
        got = self.p.notices()
        rid, other = self.row(5)["id"], self.p.work.id_of_alert("gone:1")
        self.assertRegex(other, "^alert-")
        self.assertEqual([x["work"] for x in got["live_alerts"] + got["live_cleared"]], [rid, other, rid])
        self.assertNotIn("work", self.p.summary()["live_alerts"][0])
        self.p.live_bytes = lambda: 1 / 0
        self.assertEqual(len(self.p.notices()["live_alerts"]), 2)      # it is still sent


class Switches(Base):
    """POST /api/automation has the checks of every other control."""
    def setUp(self):
        super().setUp()
        self.p.status_fn = lambda: {**STATUS, "automation_can_set": True, "recheck": {"enabled": False}}
        self.p.actions["/api/automation"] = lambda d: self.calls.append(d) or {"ok": True}

    def post(self, headers, port=None):
        return self.ask("/api/automation", {"Content-Type": "application/json", **headers}, b'{"name": "recheck", "enabled": true}', port=port)[0]

    def test_only_from_the_page_itself(self):
        page = {**PHONE, "Origin": f"https://{HOSTNAME}"}
        for wrong in ({"Origin": ""}, {"Origin": "https://evil.example"}, {"Host": "evil.example"}, {"Tailscale-User-Login": "x@example.com"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.post({**page, **wrong}), 403, wrong)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.post(page), 200)
        self.assertEqual(self.post({"Origin": f"http://127.0.0.1:{self.desk}"}, self.desk), 200)
        self.assertEqual([c["_from"] for c in self.calls], [f"the phone ({USER})", "the window"])
        self.assertIs(self.body("/api/summary", PHONE)["automation"]["recheck"]["can_set"], True)


class SwitchesReadOnly(Switches):
    extra = {"controls": False}

    def test_only_from_the_page_itself(self):
        self.assertEqual(self.post({**PHONE, "Origin": f"https://{HOSTNAME}"}), 403)
        self.assertEqual(self.calls, [])
        self.assertIs(self.body("/api/summary", PHONE)["automation"]["recheck"]["can_set"], False)
        self.assertIs(self.body("/api/summary", port=self.desk)["automation"]["recheck"]["can_set"], True)


class ReadOnly(Base):
    extra = {"controls": False}

    def test_no_logs_and_no_enabled_controls(self):
        rid = self.row(5)["id"]
        self.assertEqual(self.ask(f"/api/v2/job/{rid}/log", PHONE)[0], 403)
        self.assertFalse(any(a["enabled"] for a in self.body(f"/api/v2/job/{rid}", PHONE)["actions"] if a["call"]))
        self.assertTrue(any(a["enabled"] for a in self.body(f"/api/v2/job/{rid}", port=self.desk)["actions"] if a["call"]))


class SummaryOnly(Base):
    extra = {"live": {"detail": {"Lantern": "summary"}}}

    def everything(self, port, headers):
        rows = self.body("/api/v2/state", headers, port)["work"]["jobs"]
        paths = ["/api/live", "/api/v2/state", "/api/summary", "/metrics", "/api/issues", "/api/issues?state=all&q=PRIVATE", "/api/push", "/api/layout"]
        paths += [f"/api/v2/history?table={t}" for t in ("merges", "runs", "jobs", "base_checks", "disks", "events")]
        paths += [f"/api/v2/job/{r['id']}{tail}" for r in rows for tail in ("", "/log", "/log?step=j701", "/log?step=j701-s1")]
        return {p: self.ask(p, headers, port=port)[1].decode() for p in paths}

    def test_nothing_private_in_any_answer(self):
        for port, headers in ((self.desk, {}), (self.port, PHONE)):
            answers = self.everything(port, headers)
            self.assertIn("OPEN-TITLE", answers["/api/live"])
            for path, text in answers.items():
                for word in ("PRIVATE-PERSON", "PRIVATE-BRANCH", "PRIVATE-CHECK", "PRIVATE-JOB", "PRIVATE-STEP", "PRIVATE-PUSH", "PRIVATE-DETAIL", "PRIVATE-THREAD",
                             "PRIVATE-WORK", "PRIVATE-ACTIVITY", HIDDEN):
                    self.assertNotIn(word, text, path)
            for path in ("/api/summary", "/metrics", "/api/issues", "/api/v2/history?table=runs"):
                self.assertNotIn("PRIVATE", answers[path], path)

    def test_its_notifications_name_no_job(self):
        self.row(5)
        self.assertTrue(self.p.work.id_of_alert(f"step:{REPO}:70:x"))
        self.assertIsNone(self.p.work.id_of_alert(f"step:{HIDDEN}:71:x"))
        self.assertNotIn("lantern", json.dumps(self.p.notices()).lower())

    def test_the_row_says_what_a_summary_may(self):
        rows = self.body("/api/live", PHONE)["work"]["jobs"]
        r = next(r for r in rows if r["project"] == "Lantern" and r["title"] == "PRIVATE-TITLE")
        self.assertEqual({k for k, v in r.items() if v not in (None, [])} - {"last", "machine", "version", "workKind"},
                         {"id", "group", "state", "title", "project", "kind", "since", "detail"})
        j = self.body(f"/api/v2/job/{r['id']}", PHONE)
        self.assertEqual((j["steps"], j["actions"], j["failures"], j["runs"]), ([], [], [], []))
        self.assertEqual(self.ask(f"/api/v2/job/{r['id']}/log", PHONE)[0], 404)
        self.assertEqual(self.ask(f"/api/issues?repo={HIDDEN}", PHONE)[0], 404)

    def test_it_is_never_controlled(self):
        send = {"Origin": f"http://127.0.0.1:{self.desk}", "Content-Type": "application/json"}
        for data in ({"id": "b1", "repo": HIDDEN}, {"key": f"step:{HIDDEN}:71"}, {"deep": [{"x": "lantern"}]}):
            self.assertEqual(self.ask("/api/builds/cancel", send, json.dumps(data).encode(), port=self.desk)[0], 403)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.ask("/api/builds/cancel", send, b'{"id": "b1"}', port=self.desk)[0], 200)

    def test_a_summary_row_can_be_marked_handled_and_undone_only(self):
        def handled(d):
            out = self.p.work.handle(str(d.get("id") or "")[:60], str(d.get("marks") or "")[:60], d.get("undo") is True, d.get("why"))
            with self.p._live_lock:
                self.p._live_cache = (0.0, b"")
            return {"ok": True, "count": out["count"]}
        self.p.actions["/api/alerts/handled"] = handled
        self.p.live.checks[(HIDDEN, "1" * 40)] = [{"id": 900, "name": "PRIVATE-CHECK", "status": "completed", "conclusion": "failure", "completed_at": at(1)}]
        row = next(r for r in self.body("/api/v2/state", port=self.desk)["work"]["jobs"] if r["project"] == "Lantern" and r["state"] == "failed")
        self.assertLessEqual({k for k, v in row.items() if v not in (None, [])},
                             {"id", "group", "state", "title", "project", "kind", "since", "detail", "marks", "handled", "handledWhy",
                              "last", "machine", "version", "workKind"})
        self.assertRegex(row["marks"], r"^[0-9a-f]{16}$")
        self.assertNotIn("PRIVATE-CHECK", json.dumps(row))
        self.assertNotIn(HIDDEN, json.dumps(row))
        send = {"Origin": f"http://127.0.0.1:{self.desk}", "Content-Type": "application/json"}
        body = json.dumps({"id": row["id"], "marks": row["marks"]}).encode()
        code, answer, _ = self.ask("/api/alerts/handled", send, body, port=self.desk)
        self.assertEqual((code, json.loads(answer).get("ok")), (200, True), answer)
        done = next(r for r in self.body("/api/v2/state", port=self.desk)["work"]["jobs"] if r["id"] == row["id"])
        self.assertEqual((done["group"] != "attention", bool(done["handled"]), done["marks"]), (True, True, row["marks"]))
        undo = json.dumps({"id": row["id"], "marks": row["marks"], "undo": True}).encode()
        self.assertEqual(self.ask("/api/alerts/handled", send, undo, port=self.desk)[0], 200)
        back = next(r for r in self.body("/api/v2/state", port=self.desk)["work"]["jobs"] if r["id"] == row["id"])
        self.assertEqual((back["group"], bool(back["handled"])), ("attention", False))
        for name in ("/api/alerts/snooze", "/api/actions/cancel"):
            self.p.actions[name] = lambda d, name=name: self.calls.append((name, dict(d))) or {"ok": True}
        for path, data in (("/api/alerts/snooze", {"key": f"check:{HIDDEN}:900", "hours": 1}),
                           ("/api/actions/cancel", {"repo": HIDDEN, "id": 70}),
                           ("/api/alerts/handled", {"id": row["id"], "marks": row["marks"], "why": "PRIVATE"})):
            self.assertEqual(self.ask(path, send, json.dumps(data).encode(), port=self.desk)[0], 403, path)
        self.assertEqual(self.calls, [])


class MainProjectSummaryOnly(Base):
    extra = {"live": {"detail": {"Harbor": "summary"}}}

    def test_builds_logs_and_controls_of_this_backends_own_project(self):
        s = self.body("/api/summary", PHONE)
        self.assertEqual((s["repo"], s["builds"], s["jobs"], s["log"], s["merge"], s["machines"][0]["job"]), ("", [], [], [], None, None))
        self.assertEqual(self.ask("/api/jobs/log?id=7", PHONE)[0], 404)
        rows = [r for r in self.body("/api/live", PHONE)["work"]["jobs"] if r["kind"] == "build"]
        self.assertTrue(rows)
        self.assertEqual({r["detail"] for r in rows}, {"summary"})
        for r in rows:
            self.assertEqual(self.ask(f"/api/v2/job/{r['id']}/log", PHONE)[0], 404)
        send = {"Origin": f"http://127.0.0.1:{self.desk}", "Content-Type": "application/json"}
        self.assertEqual(self.ask("/api/jobs/cancel", send, b'{"id": 7}', port=self.desk)[0], 403)
        self.p.actions["/api/automation"] = self.p.actions["/api/restart"]
        self.assertEqual(self.ask("/api/automation", send, b'{"name": "unjam", "enabled": true}', port=self.desk)[0], 403)
        self.assertEqual(STATUS["repo"], REPO)


if __name__ == "__main__":
    unittest.main()

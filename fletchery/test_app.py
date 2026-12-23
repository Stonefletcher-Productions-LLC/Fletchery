"""The backend (app.py): one backend per state folder, builds kept across the upgrade, what only it flags on Live, and
the controls: each one logs who used it, and checks what it is given."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import app  # noqa: E402
from config import Config  # noqa: E402


class LockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_backend_per_state_folder(self):
        lock = app.take_lock(self.dir)
        self.assertEqual(lock.read_text().split()[0], str(os.getpid()))
        lock.write_text(f"{os.getppid()}\n")   # another process that is alive holds it
        with self.assertRaises(app.Busy):
            app.take_lock(self.dir)

    def test_a_lock_left_by_a_gone_process_is_taken_over(self):
        (self.dir / "fletchery.lock").write_text("999999999\n")
        self.assertEqual(app.take_lock(self.dir).read_text().split()[0], str(os.getpid()))
        (self.dir / "fletchery.lock").write_text("garbage")
        self.assertEqual(app.take_lock(self.dir).read_text().split()[0], str(os.getpid()))


class StateTests(unittest.TestCase):
    def test_builds_come_over_from_the_old_state_once(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "state.json").write_text(json.dumps({"builds": [{"id": "a"}], "tasks": {"1": {}}}), encoding="utf-8")
            s = app.State(d)
            self.assertEqual(s.builds, [{"id": "a"}])
            s.builds.append({"id": "b"})
            s.save()
            self.assertEqual([r["id"] for r in app.State(d).builds], ["a", "b"])


HOUR_AGO = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeMachines:
    def __init__(self):
        self.calls = []
        self.held = False

    def view(self, jobs=40):
        return {"machines": [{"name": "NODE-01", "online": False, "last_seen": HOUR_AGO},
                             {"name": "NODE-02", "online": True, "job": {"id": 9, "state": "running", "machine": "NODE-02", "recipe": "package",
                                                                         "params": {"version": "0.4.6"}, "ref": "main", "started": HOUR_AGO,
                                                                         "steps": [{"name": "BuildContent", "state": "passed"},
                                                                                   {"name": "Package 0.4.6", "state": "running"}]}}],
                "jobs": [{"id": 3, "state": "queued", "created": "2000-01-01T00:00:00Z", "requested_by": "build 0.4.6"}]}

    def cancel(self, job):
        self.calls.append(("cancel", job))
        return "stopping"

    def retry(self, job, by):
        self.calls.append(("retry", job, by))
        return job + 10

    def set_held(self, on):
        self.held = on
        return on

    def set_paused(self, name, kind, on):
        self.calls.append(("pause", name, kind, on))
        return [kind] if on else []


class DefaultsTests(unittest.TestCase):
    """The helpers are off until the profile asks, and an older setup is told once which keys it lacks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def start(self, old=True, portal=None, **merge):
        if old and not (self.dir / "activity.jsonl").exists():
            (self.dir / "activity.jsonl").write_text(json.dumps({"at": "x", "line": "started"}) + "\n", encoding="utf-8")
        cfg = Config()
        cfg.name, cfg.repo, cfg.state_dir = "Harbor", "example/harbor", self.tmp.name
        cfg.merge_helper, cfg.portal = merge, portal if portal is not None else {}
        a = app.App(cfg, log_print=lambda *x, **k: None)
        return a, [r["line"] for r in a.lines if "Defaults changed" in r["line"]]

    def test_the_helpers_run_only_when_the_profile_says_true(self):
        keys = ("autoRerun", "autoRequeue", "autoUnjam")
        for live, want in ((None, False), ({}, False), ({k: False for k in keys}, False), ({k: "yes" for k in keys}, False),
                           ({k: True for k in keys}, True)):
            a, _ = self.start(portal={} if live is None else {"live": live})
            self.assertEqual([a.recheck.enabled, a.requeue.enabled, a.unjam.enabled], [want] * 3, live)
        self.assertFalse(a.merge.setting("enabled"))

    def test_an_older_setup_is_told_once_which_keys_to_set(self):
        _, told = self.start()
        text = " ".join(told)
        for key in ("enabled", "fixChecks", "fixConflicts", "repos", "autoMerge", "mergeRepos", "budgetUntil", "autoRerun",
                    "autoRequeue", "autoUnjam", "workers.mergeHelper", "workers.portal.live"):
            self.assertIn(key, text)
        self.assertTrue(all(len(x) <= 300 for x in told), [len(x) for x in told])      # the page shows 300 characters
        a, _ = self.start()
        self.assertEqual(sum("Defaults changed" in r["line"] for r in a.lines), len(told))    # not again

    def test_a_new_setup_and_one_that_says_what_it_wants_hear_nothing(self):
        self.assertEqual(self.start(old=False)[1], [])
        (self.dir / "defaults-notice.json").unlink()
        keys = {"autoRerun": True, "autoRequeue": False, "autoUnjam": False}
        _, told = self.start(portal={"live": keys}, enabled=True, fixChecks=True, fixConflicts=True, repos="own", backend="subscription",
                             autoMerge=True, mergeRepos=[{"repo": "example/harbor"}])
        self.assertEqual(told, [])
        (self.dir / "defaults-notice.json").unlink()
        self.assertEqual(self.start(portal={"live": keys}, enabled=False)[1], [])


class Switches(unittest.TestCase):
    """The automatic repairs, switched from the page and saved in the profile."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "Harbor.json"
        self.data = {"name": "Harbor", "workers": {"mergeHelper": {"budgetUsd": 40.0}, "portal": {"hosts": ["pc.example"], "live": {"interval": 30, "autoUnjam": False}}},
                     "later": [1, "é"]}
        self.put(json.dumps(self.data, indent=4, ensure_ascii=False) + "\n")

    def put(self, text, encoding="utf-8", newline="\n"):
        with open(self.file, "w", encoding=encoding, newline=newline) as f:
            f.write(text)

    def start(self):
        cfg = Config.load(self.file)
        cfg.name, cfg.repo, cfg.state_dir = "Harbor", "example/harbor", str(self.dir / "state")
        self.app = app.App(cfg, log_print=lambda *a, **k: None)
        return self.app.actions()["/api/automation"]

    def test_only_that_switch_changes(self):
        for encoding, newline in (("utf-8", "\n"), ("utf-8-sig", "\r\n")):
            self.put(json.dumps(self.data, indent=4, ensure_ascii=False) + "\n", encoding, newline)
            before, act = self.file.read_bytes(), self.start()
            self.assertEqual([getattr(self.app, n).enabled for n in ("recheck", "unjam", "requeue")], [False] * 3)
            self.assertTrue(self.app.status()["automation_can_set"])
            self.assertEqual(act({"name": "recheck", "enabled": True, "_from": "the window"}), {"name": "recheck", "enabled": True})
            self.assertEqual([getattr(self.app, n).enabled for n in ("recheck", "unjam", "requeue")], [True, False, False])
            want = json.loads(json.dumps(self.data))
            want["workers"]["portal"]["live"]["autoRerun"] = True
            text = (json.dumps(want, indent=4, ensure_ascii=False) + "\n").replace("\n", newline)
            self.assertEqual(self.file.read_bytes(), text.encode(encoding))      # order, spacing, line ends and letters too
            self.assertEqual((self.dir / "state" / "profile-before-switch.json").read_bytes(), before)
            act = self.start()
            self.assertTrue(self.app.recheck.enabled)                            # it stays on after a restart
            act({"name": "recheck", "enabled": False})
            self.assertFalse(self.app.recheck.enabled)
            self.assertIs(json.loads(self.file.read_text(encoding="utf-8-sig"))["workers"]["portal"]["live"]["autoRerun"], False)
        self.assertIn("automatic repair: recheck turned off (from the window)", [r["line"] for r in self.app.lines])
        self.assertEqual(list(self.dir.glob("*.tmp")), [])

    def test_only_known_names_and_plain_answers(self):
        act, before = self.start(), self.file.read_bytes()
        for data in ({}, {"name": "merge", "enabled": True}, {"name": "autoRerun", "enabled": True}, {"name": ["recheck"], "enabled": True},
                     {"name": "recheck"}, {"name": "recheck", "enabled": 1}, {"name": "recheck", "enabled": "true"}, {"name": "__class__", "enabled": True}):
            with self.assertRaises(ValueError, msg=data):
                act(data)
        self.assertEqual(self.file.read_bytes(), before)

    def test_a_profile_that_cannot_be_changed_safely_stays(self):
        act = self.start()
        for text in ("{", "[]", '{"workers": {}}', '{"workers": {"portal": {"live": false}}}', '{"workers": {"portal": {}}}',
                     '{"workers": {"portal": {"port": 1, "port": 2}}}'):
            self.put(text)
            with self.assertRaises(ValueError, msg=text):
                act({"name": "unjam", "enabled": True})
            self.assertEqual((self.file.read_text(encoding="utf-8"), self.app.unjam.enabled), (text, False))
        self.file.unlink()
        with self.assertRaises(ValueError):
            act({"name": "unjam", "enabled": True})
        self.assertFalse(self.file.exists())
        self.assertFalse(self.app.status()["automation_can_set"])

    def test_without_a_profile_or_with_live_off_there_is_no_switch(self):
        self.put('{"workers": {"portal": {"port": 8772, "live": false}}}')
        self.start()
        self.assertFalse(self.app.status()["automation_can_set"])
        self.app.cfg._path = None
        self.assertFalse(self.app.status()["automation_can_set"])
        with self.assertRaises(ValueError):
            self.app.actions()["/api/automation"]({"name": "unjam", "enabled": True})


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cfg = Config()
        cfg.name, cfg.repo, cfg.state_dir = "Harbor", "example/harbor", self.tmp.name
        self.app = app.App(cfg, log_print=lambda *a, **k: None)
        self.acts = self.app.actions()

    def tearDown(self):
        self.tmp.cleanup()

    def lines(self):
        return [r["line"] for r in self.app.lines]

    def test_restart_says_who_and_the_backend_exits_to_be_started_again(self):
        self.acts["/api/restart"]({"_from": "the phone (you@example.com)"})
        self.assertIn("restart requested from the phone (you@example.com)", self.lines())
        self.assertEqual(self.app.serve(check_every=0.01), app.RESTART_EXIT)

    def test_status_names_the_running_code(self):
        s = self.app.status()
        self.assertEqual((s["version"], len(s["version"])), (app.code_fingerprint()[:8], 8))
        self.assertTrue(s["started"])

    def test_the_quarantine_settings_in_the_profile_count(self):
        import scratch
        profile = Path(self.tmp.name) / "p.json"
        profile.write_text(json.dumps({"name": "Harbor", "workers": {"stateDir": self.tmp.name, "scratchRoots": ["x"], "scratchMode": "remove",
            "scratchPlanHours": 48, "scratchQuarantineDir": "D:/kept", "scratchQuarantineDays": 14}}), encoding="utf-8")
        seen = []
        with patch.object(scratch, "retain", side_effect=lambda roots, **k: seen.append(k) or {"checked_at": "", "mode": k["mode"], "error": "",
                          "freed_bytes": 0, "trimmed": [], "quarantined": [], "removed": []}):
            for cfg in (Config.load(profile), self.app.cfg):
                cfg.scratch_roots = ["x"]
                app.App(cfg, log_print=lambda *a, **k: None)._scratch()
        self.assertEqual([(k["plan_hours"], k["quarantine_dir"], k["quarantine_days"]) for k in seen], [(48, "D:/kept", 14), (24, "", 7)])

    def test_machine_controls_need_build_machines(self):
        for path in ("/api/jobs/cancel", "/api/jobs/retry", "/api/machines/pause", "/api/machines/hold", "/api/machines/off"):
            with self.assertRaises(ValueError, msg=path):
                self.acts[path]({"id": 1, "on": True})

    def test_machine_controls_log_who_used_them(self):
        fake = FakeMachines()
        self.app.machines = SimpleNamespace(machines=fake)
        self.assertEqual(self.acts["/api/jobs/cancel"]({"id": 7, "_from": "the window"}), {"state": "stopping"})
        self.assertEqual(self.acts["/api/jobs/retry"]({"id": 7, "_from": "the window"}), {"id": 17})
        self.acts["/api/machines/pause"]({"name": "NODE-01", "on": True, "_from": "the window"})
        self.assertEqual(self.acts["/api/machines/hold"]({"on": True, "_from": "the window"}), {"held": True})
        self.assertEqual(fake.calls, [("cancel", 7), ("retry", 7, "run again from the window"), ("pause", "NODE-01", "builds", True)])
        self.assertIn("machines: job 7 stopping (from the window)", self.lines())
        self.assertIn("machines: NODE-01 paused (from the window)", self.lines())
        self.assertTrue(any(line.startswith("machines: all paused") for line in self.lines()))

    def test_the_off_switch_logs_who_used_it_and_reaches_the_card(self):
        from machines import Machines
        m = Machines(self.tmp.name, "example/harbor")
        m.add_machine("NODE-01")
        self.app.machines = SimpleNamespace(machines=m, error="")
        self.assertEqual(self.acts["/api/machines/off"]({"name": "NODE-01", "on": False, "_from": "the window"}), {"off": True})
        card = self.app.status()["machines"]["machines"][0]
        self.assertEqual((card["off"], card["github"]["state"]), (True, "open"))
        self.assertIn("not covered", card["github"]["text"])
        self.assertEqual(self.acts["/api/machines/off"]({"name": "NODE-01", "on": True, "_from": "the window"}), {"off": False})
        self.assertIsNone(self.app.status()["machines"]["machines"][0]["github"])
        self.assertIn("machines: NODE-01 turned off: no new work, a running job finishes (from the window)", self.lines())
        self.assertIn("machines: NODE-01 turned on (from the window)", self.lines())
        for bad in ({"name": "NODE-01"}, {"name": "NODE-01", "on": "no"}, {"name": "NODE-09", "on": True}):
            with self.assertRaises(ValueError, msg=bad):
                self.acts["/api/machines/off"](bad)

    def test_actions_runs_only_in_watched_repositories(self):
        posted = []
        self.app.gh = SimpleNamespace(api=lambda *a: posted.append(a))
        self.app.portal = SimpleNamespace(live=SimpleNamespace(repos=[{"full_name": "example/harbor"}], _wake=SimpleNamespace(set=lambda: None)))
        for bad in ({"repo": "someone/else", "id": 5}, {"repo": "example/harbor", "id": 0}, {"repo": "example/harbor", "id": -3}):
            with self.assertRaises(ValueError, msg=bad):
                self.acts["/api/actions/cancel"](bad)
        self.acts["/api/actions/rerun"]({"repo": "example/harbor", "id": 5, "failed": True})
        self.acts["/api/actions/cancel"]({"repo": "example/harbor", "id": 6})
        self.acts["/api/actions/rerun-job"]({"repo": "example/harbor", "id": 77})
        with self.assertRaises(ValueError):
            self.acts["/api/actions/rerun-job"]({"repo": "someone/else", "id": 77})
        self.assertEqual([p[0] for p in posted], ["repos/example/harbor/actions/runs/5/rerun-failed-jobs",
                                                  "repos/example/harbor/actions/runs/6/cancel",
                                                  "repos/example/harbor/actions/jobs/77/rerun"])

    def test_snooze_an_alert(self):
        import alerts
        live = SimpleNamespace(alerts=alerts.Alerts())
        self.app.portal = SimpleNamespace(live=live)
        self.assertTrue(self.acts["/api/alerts/snooze"]({"key": "runner:N", "hours": 4})["until"])
        self.acts["/api/alerts/snooze"]({"group": "Acme/Game", "hours": 24})
        self.assertEqual(set(live.alerts.snoozed), {"runner:N", "group:Acme/Game"})
        for bad in ({"key": "x", "hours": 2}, {"hours": 1}, {"key": "x", "hours": "soon"}):
            with self.assertRaises(ValueError, msg=bad):
                self.acts["/api/alerts/snooze"](bad)
        self.acts["/api/alerts/snooze"]({"key": "runner:N", "hours": 0})
        self.assertEqual(set(live.alerts.snoozed), {"group:Acme/Game"})
        self.assertIn("alerts: alert runner:N snoozed 4 h (from the window)", self.lines())

    def test_mark_as_handled(self):
        import threading
        asked = []
        work = SimpleNamespace(handle=lambda *a: asked.append(a) or {"count": 2, "title": "2 jobs did not start"})
        self.app.portal = SimpleNamespace(work=work, _live_lock=threading.Lock(), _live_cache=(1.0, b"old"))
        self.assertEqual(self.acts["/api/alerts/handled"]({"id": "local-1", "marks": "ab", "why": "replaced"}), {"ok": True, "count": 2})
        self.acts["/api/alerts/handled"]({"id": "local-1", "marks": "ab", "undo": True})
        self.assertEqual(asked, [("local-1", "ab", False, "replaced"), ("local-1", "ab", True, None)])
        self.assertEqual(self.app.portal._live_cache, (0.0, b""))      # the next read shows it

    def test_a_new_build_ignores_who_sent_it(self):
        with self.assertRaises(ValueError):   # no build machines: refused, and `_from` never reaches the row
            self.acts["/api/builds/add"]({"version": "0.4.6", "_from": "the window"})

    def test_live_flags_a_silent_worker_and_a_job_nobody_takes(self):
        self.app.machines = SimpleNamespace(machines=FakeMachines())
        keys = [b["key"] for b in self.app.machine_blockers()]
        self.assertEqual(keys, ["worker:NODE-01", "job:3"])

    def test_a_machine_that_is_off_or_away_is_no_alert(self):
        for flag in ("off", "roams"):
            fake = FakeMachines()
            view = fake.view()
            view["machines"][0][flag] = True
            fake.view = lambda jobs=40, view=view: view
            self.app.machines = SimpleNamespace(machines=fake)
            self.assertNotIn("worker:NODE-01", [b["key"] for b in self.app.machine_blockers()], flag)

    def test_a_job_says_why_a_machine_does_not_take_it(self):
        job = {"id": 3, "recipe": "checkout-only", "labels": [], "state": "queued"}
        for m, why in (({"online": True, "off": True}, "turned off"), ({"online": False, "roams": True}, "away"), ({"online": True, "rest": "battery"}, "on battery"),
                       ({"online": True, "stats": {"hold_file": True, "pause_file": True}}, "in use")):
            self.assertIn(why, app.job_waits_for(job, [{"name": "NODE-01", "labels": [], **m}])[0][1], m)

    def test_live_shows_the_builds_this_backend_runs(self):
        self.app.machines = SimpleNamespace(machines=FakeMachines())
        self.assertEqual(self.app.machine_jobs(), [{"machine": "NODE-02", "kind": "queued", "since": "2000-01-01T00:00:00Z",
                                                    "title": "Fletchery job: None (job #3)", "detail": "running job #9 first"},
                                                   {"machine": "NODE-02", "kind": "building", "since": HOUR_AGO,
                                                    "title": "Fletchery build 0.4.6 (job #9)",
                                                    "detail": "step: Package 0.4.6 · from main"}])


if __name__ == "__main__":
    unittest.main()

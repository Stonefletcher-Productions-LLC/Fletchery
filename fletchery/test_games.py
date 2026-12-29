"""Builds of any game (games.py, builds.py, the worker's "projects"): the settings and what is wrong with them, where a build
would run, one queued for a machine that lists it, one made by a GitHub workflow, everything a machine refuses, a real
build from a local git repository, and what a project that shows only a summary leaves on the page."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["ProgramData"] = tempfile.mkdtemp(prefix="fletchery-test-")   # never this machine's own queue setting
for _name in [n for n in os.environ if n.startswith(("FLETCHERY_QUEUE_", "LS_"))]:
    del os.environ[_name]
sys.path.insert(0, str(Path(__file__).parent))
import app  # noqa: E402
import builds  # noqa: E402
import games  # noqa: E402
import machines  # noqa: E402
import node_worker  # noqa: E402
import portal  # noqa: E402
import publish  # noqa: E402
import push  # noqa: E402
import work  # noqa: E402

SHA, OTHER = "b" * 40, "c" * 40
NOW = datetime(2026, 11, 11, 22, 0, tzinfo=timezone.utc)
HARBOR = {"name": "Harbor", "repo": "example/harbor", "engine": "Unreal 5.8", "branch": "staging", "kinds": [{"name": "Release", "recipe": "package"}]}
ORCHARD = {"name": "Orchard", "repo": "example/orchard", "engine": "Unreal 5.8", "kinds": [
    {"name": "Test", "version": "required", "labels": ["unreal:5.8"], "ramGb": 16, "timeoutMinutes": 90, "tests": True},
    {"name": "Console", "disabled": "The console tools are not installed anywhere yet."}]}
LANTERN = {"name": "Lantern", "repo": "example/lantern", "engine": "Java", "kinds": [
    {"name": "Installer", "workflow": "installer.yml", "version": "optional", "inputs": {"version": "{version}", "sign": False, "from": "{branch}"}}]}


class GitHub:
    """Answers from `rows` ({path start: answer}), and notes what it was asked."""
    def __init__(self):
        self.asked, self.sent, self.rows = [], [], {}

    def api(self, path, method="GET", body=None, paginate=False, fresh=False):
        self.asked.append(path)
        if method != "GET":
            self.sent.append((path, method, body))
            return None
        for start in sorted(self.rows, key=len, reverse=True):
            if path.startswith(start):
                if isinstance(self.rows[start], Exception):
                    raise self.rows[start]
                return self.rows[start]
        raise RuntimeError(f"gh: Not Found (HTTP 404) {path}")


class Base(unittest.TestCase):
    projects = [HARBOR, ORCHARD, LANTERN]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.gh, self.logs = GitHub(), []
        self.gh.rows.update({"repos/example/orchard/commits/": {"sha": SHA}, "repos/example/lantern/commits/": {"sha": SHA}})
        self.m = machines.Machines(self.tmp.name, "example/harbor")
        self.engine = SimpleNamespace(
            state=SimpleNamespace(builds=[], save=lambda: None), state_dir=Path(self.tmp.name), wake=lambda: None, log=self.logs.append, gh=self.gh,
            cfg=SimpleNamespace(base_branch="staging", repo="example/harbor", name="Harbor", builds={"projects": self.projects}),
            machines=SimpleNamespace(machines=self.m, resolve=lambda ref: SHA))
        self.b = builds.Builds(self.engine)

    def tearDown(self):
        self.tmp.cleanup()

    def machine(self, name="Build-box", labels=("os:windows", "role:cook", "unreal:5.8"), ram=32, can=(("Orchard", "Test"),), heavy=True, version="12", **stats):
        self.m.add_machine(name)
        self.m.seen(name, "100.64.0.20", list(labels), ram, version, stats,
                    [{"project": p, "kind": k, "heavy": heavy, "tests": True} for p, k in can])

    def card(self, name):
        return next(p for p in self.b.view()["projects"] if p["name"] == name)

    def add(self, **over):
        return self.b.add({"project": "Orchard", "kind": "Test", "version": "0.4", "at": NOW.isoformat(), **over})


class SettingsTests(Base):
    def read(self, *projects, **conf):
        self.engine.cfg.builds = {"projects": list(projects), **conf}
        return games.read(self.engine.cfg)

    def test_without_projects_there_is_the_profiles_own_game_and_nothing_changes(self):
        for conf in (None, {}, {"nodeLabels": ["unreal:5.8"]}):
            self.engine.cfg.builds = conf
            p, = games.read(self.engine.cfg)
            k, = p["kinds"]
            self.assertEqual((p["name"], p["repo"], p["branch"], p["legacy"]), ("Harbor", "example/harbor", "staging", True))
            self.assertEqual((k["how"], k["version"], k["tests"], k["labels"][:2]), ("package", "required", True, ["os:windows", "role:cook"]))
        self.machine(can=())
        row = self.b.add({"version": "0.3.9", "at": NOW.isoformat()})
        self.assertNotIn("project", row)
        self.b.tick(NOW)
        job = self.m.job(self.b.rows[0]["job"])
        self.assertEqual((job["recipe"], job["params"], job["requested_by"]), ("package", {"version": "0.3.9", "tests": ""}, "build 0.3.9"))
        self.assertEqual(self.gh.asked, [], "no new questions to GitHub")

    def test_a_mistake_is_said_on_its_own_card_and_the_others_still_work(self):
        good = dict(ORCHARD)
        for bad, said in (({**good, "repo": "orchard"}, "owner/name"), ({**good, "kinds": []}, "`kinds`"),
                          ({**good, "kinds": [{"name": "Test", "commands": [["x"]]}]}, "never in the profile"),
                          ({**good, "kinds": [{"name": "Test", "recipe": "package"}]}, "own repository"),
                          ({**good, "kinds": [{"name": "Test", "workflow": "../x.yml"}]}, "`workflow`"),
                          ({**good, "kinds": [{"name": "Test", "workflow": "x.yml", "inputs": {"v": "{sha}"}}]}, "{version}"),
                          ({**good, "kinds": [{"name": "Test", "version": "maybe"}]}, "`version`"),
                          ({**good, "kinds": [{"name": "Test", "labels": "os:windows"}]}, "`labels`"),
                          ({**good, "kinds": [{"name": "Test", "ramGb": True}]}, "`ramGb`"),
                          ({**good, "kinds": [{"name": "Test"}, {"name": "test"}]}, "same name"),
                          ({**good, "branch": "a..b"}, "`branch`"), ({**good, "publish": "github"}, "`publish`")):
            wrong, right = self.read(bad, LANTERN)
            self.assertIn(said, wrong["disabled"], bad)
            self.assertEqual((wrong["kinds"], right["disabled"], right["kinds"][0]["how"]), ([], "", "github"))
        self.assertIn("needs a name", self.read({"repo": "a/b"})[0]["disabled"])
        self.assertIn("two games", self.read(ORCHARD, ORCHARD)[1]["disabled"])
        self.assertEqual(self.read({"name": "Quarry", "repo": "example/quarry", "disabled": "Waiting for its artist."})[0]["disabled"], "Waiting for its artist.")
        self.engine.cfg.builds = {"projects": {"name": "x"}}
        self.assertIn("object", games.read(self.engine.cfg)[0]["disabled"])

    def test_versions(self):
        for good in ("7", "0.4", "0.4.9", "1.2.3.4"):
            self.assertTrue(games.VERSION.match(good), good)
        for bad in ("", "v1", "1.2.3.4.5", "01.2", "1.", "1.2;calc", "1.2\n"):
            self.assertFalse(games.VERSION.fullmatch(bad), bad)
        self.assertEqual([games.bump(v) for v in ("0.4.9", "7", "1.2")], ["0.4.10", "8", "1.3"])
        self.assertEqual(games.newest_tag(["v0.4.9", "installer-v0.4.10", "build-0.4.8-0123456789", "web-68", "nightly"]), "0.4.10")
        self.assertEqual(games.newest_tag(["web-68", None]), "")


class WhereTests(Base):
    """The one line that says where a build would run, and what is missing when it cannot."""
    def says(self, name="Orchard", kind=0):
        k = self.card(name)["kinds"][kind]
        return k["can"], k["text"]

    def test_no_machine_at_all_none_that_lists_it_and_one_that_lacks_something(self):
        self.assertEqual(self.says(), (False, "No build machine has signed in yet (docs/MACHINES.md)."))
        self.machine(can=(), version="11")          # an old worker: it knows no games, so it is offered none
        self.assertFalse(self.says()[0])
        self.assertIn("No machine is set up to build this yet", self.says()[1])
        self.machine("Small", labels=["os:windows"], ram=8)
        self.assertEqual(self.says(), (False, "No machine can build this now: needs Unreal 5.8, 16 GB of memory."))
        with self.assertRaisesRegex(ValueError, "needs Unreal 5.8"):
            self.add()
        self.engine.machines = None
        self.assertIn("No build machines are set up yet", self.says()[1])
        self.assertEqual(self.says("Lantern"), (True, "GitHub, starts now"))

    def test_free_busy_in_use_and_away(self):
        self.machine()
        self.assertEqual(self.says(), (True, "Build-box, starts now"))
        self.add()
        self.b.tick(NOW)
        self.assertEqual(self.says(), (True, "Build-box, after 1 job"))
        self.m.claim("Build-box")
        self.add(version="0.5")
        self.b.tick(NOW)
        self.assertEqual(self.says(), (True, "Build-box, after 2 jobs"))
        self.b.cancel(self.b.rows[1]["id"])         # one still runs on Build-box, none waits
        self.m.seen("Build-box", "100.64.0.20", ["unreal:5.8"], 32, "12", {"paused": True, "pause_file": True}, [{"project": "Orchard", "kind": "Test"}])
        self.machine("Desk", lease="someone's cook", lease_only=True, paused=True)
        self.assertEqual(self.says(), (True, "Desk, after what it is busy with now"))
        self.machine("Desk", heavy=False, lease="someone's cook", lease_only=True, paused=True)
        self.assertEqual(self.says(), (True, "Desk, starts now"), "a light build does not wait for the queue")
        self.machine("Desk", pause_file=True, paused=True)
        self.assertEqual(self.says(), (True, "Build-box is paused: the build waits until it is back."))

    def test_off_in_use_on_battery_and_away(self):
        self.machine(hold_file=True, pause_file=True, paused=True)
        self.assertEqual(self.says(), (True, "Build-box is in use: the build waits until it takes work again."))
        self.m.roaming = {"build-box"}
        self.m.seen("Build-box", "100.64.0.20", stats={"on_battery": True})
        self.assertEqual(self.says(), (True, "Build-box is on battery: the build waits until it takes work again."))
        self.m.set_off("Build-box", True)
        self.assertEqual(self.says(), (True, "Build-box is turned off: the build waits until it takes work again."))
        self.machine("Desk")
        self.assertEqual(self.says(), (True, "Desk, starts now"))

    def test_a_game_with_no_kind_that_works_says_why(self):
        self.machine()
        self.assertEqual((self.card("Orchard")["can"], self.card("Orchard")["why"]), (True, ""))
        self.assertEqual(self.says(kind=1), (False, "The console tools are not installed anywhere yet."))
        self.m.revoke("Build-box")
        c = self.card("Orchard")
        self.assertFalse(c["can"])
        self.assertIn("Test: No build machine", c["why"])
        self.assertIn("Console: The console tools", c["why"])

    def test_the_next_version(self):
        self.gh.rows["repos/example/orchard/tags"] = [{"name": "v0.7"}, {"name": "v0.10"}]
        for _ in range(3):                          # one repository at each look
            self.b.tick(NOW)
        self.assertEqual(self.card("Orchard")["kinds"][0]["next"], "0.11")
        self.machine()
        self.add(version="1.2.3")
        self.assertEqual(self.card("Orchard")["kinds"][0]["next"], "1.2.4")
        asked = len(self.gh.asked)
        for _ in range(4):
            self.b._read_tags()
        self.assertLessEqual(len(self.gh.asked) - asked, 2, "each repository's tags are read once in hours")


class QueueTests(Base):
    def test_what_a_request_may_ask_for(self):
        self.machine()
        for bad, said in (({"project": "Nope"}, "No game called"), ({"kind": "Nope"}, "Choose what to build"), ({"kind": ""}, "Choose what to build"),
                          ({"kind": "Console"}, "console tools"), ({"version": ""}, "version"), ({"version": "1.2 && calc"}, "version"),
                          ({"ref": "a..b"}, "branch"), ({"ref": "--upload-pack=x"}, "branch"), ({"repeat": "weekly"}, "every day")):
            with self.assertRaisesRegex(ValueError, said, msg=bad):
                self.add(**bad)
        with self.assertRaisesRegex(ValueError, "GitHub builds the newest commit"):
            self.b.add({"project": "Lantern", "ref": SHA})
        with self.assertRaisesRegex(ValueError, "no extra tests"):
            self.b.add({"project": "Lantern", "tests": "full"})
        self.assertEqual(self.b.rows, [])

    def test_a_job_names_the_game_and_never_a_command(self):
        self.machine()
        self.add(tests="full")
        self.b.tick(NOW)
        row = self.b.rows[0]
        self.assertEqual((row["project"], row["kind"], row["repo"], row["ref"], row["state"]), ("Orchard", "Test", "example/orchard", "main", "queued"))
        job = self.m.claim("Build-box")
        self.assertEqual({k: job[k] for k in ("recipe", "repo", "sha", "params", "timeout_minutes")}, {
            "recipe": "build", "repo": "example/orchard", "sha": SHA, "timeout_minutes": 90,
            "params": {"project": "Orchard", "kind": "Test", "version": "0.4", "tests": "full"}})
        self.m.finish("Build-box", job["id"], 1, "Build failed (exit 1)")
        self.b.tick(NOW)
        self.assertEqual((row["state"], row["reason"]), ("failed", "Build failed (exit 1)"))
        self.b.retry(row["id"])
        self.b.tick(builds.utc())
        again = self.m.claim("Build-box")
        self.assertEqual((again["repo"], again["params"]), (job["repo"], job["params"]))
        self.m.finish("Build-box", again["id"], 1)
        third = self.m.job(self.m.retry(again["id"]))
        self.assertEqual((third["repo"], third["params"], third["labels"]), (job["repo"], job["params"], ["unreal:5.8"]))

    def test_only_a_machine_that_lists_the_game_is_given_it(self):
        self.machine()
        self.machine("Old", can=(), version="11")
        self.machine("Other", can=(("Orchard", "Console"), ("Lantern", "Test")))
        self.add()
        self.b.tick(NOW)
        self.assertIsNone(self.m.claim("Old"))
        self.assertFalse(self.m.round_waiting("Old"))
        self.assertIsNone(self.m.claim("Other"))
        waits = app.job_waits_for(self.m.job(self.b.rows[0]["job"]), self.m.view()["machines"])
        self.assertEqual([name for name, _ in waits], ["Build-box"])
        self.assertTrue(self.m.round_waiting("Build-box"))
        self.assertIsNotNone(self.m.claim("Build-box"))

    def test_a_light_build_runs_beside_the_queue_and_asks_nobody_to_wait(self):
        self.machine(heavy=False)
        self.add()
        self.b.tick(NOW)
        self.assertFalse(self.m.round_waiting("Build-box"))
        job = self.m.claim("Build-box", rounds_only=True)
        self.assertEqual((job["recipe"], job["round"]), ("build", False))

    def test_what_a_machine_reports_is_cleaned(self):
        got = machines.clean_builds([{"project": "Orchard", "kind": "Test", "commands": ["x"], "heavy": False}, {"project": "Orchard", "kind": "Test"},
                                     {"project": "<b>", "kind": "Test"}, "x", {"project": "A", "kind": 3}])
        self.assertEqual(got, [{"project": "Orchard", "kind": "Test", "heavy": False, "tests": False}])
        self.assertEqual(machines.clean_builds("x"), [])

    def test_a_branch_that_is_not_there_ends_the_build(self):
        self.machine()
        self.gh.rows["repos/example/orchard/commits/"] = RuntimeError("gh: Not Found (HTTP 404)")
        self.add(ref="gone")
        self.b.tick(NOW)
        self.assertEqual((self.b.rows[0]["state"], self.b.rows[0]["reason"]), ("failed", "example/orchard has no branch or commit gone."))
        self.gh.rows["repos/example/orchard/commits/"] = RuntimeError("could not connect")
        self.add()
        self.b.tick(NOW)
        self.assertEqual(self.b.rows[1]["state"], "scheduled", "asked again at the next look")

    def test_a_game_taken_out_of_the_settings(self):
        self.machine()
        self.add()
        self.engine.cfg.builds = {"projects": [HARBOR]}
        self.b.tick(NOW)
        self.assertEqual((self.b.rows[0]["state"], self.b.rows[0]["reason"]), ("failed", "This game is no longer in the settings."))

    def test_old_rows_stay_the_profiles_own_and_every_game_keeps_its_last_builds(self):
        old = {"id": "a", "version": "0.3.9", "ref": "staging", "state": "done", "created": "2026-01-01T00:00:00+00:00", "finished": "2026-01-01T00:00:00+00:00", "output": ""}
        self.b.rows.append(old)
        self.assertEqual(self.b.project_of(old)["name"], "Harbor")
        self.assertEqual(self.card("Harbor")["kinds"][0]["next"], "0.3.10")
        self.b.rows.append({**old, "id": "o", "project": "Orchard", "kind": "Test"})
        self.b.rows.extend({**old, "id": f"n{i}", "finished": f"2026-02-{i % 28 + 1:02}T00:00:00+00:00"} for i in range(40))
        self.b._trim()
        self.assertEqual(len(self.b.rows), builds.KEEP_FINISHED + 1)
        self.assertIn("o", [r["id"] for r in self.b.rows])

    def test_the_folder_opens_only_in_the_window_and_only_a_recorded_one(self):
        folder = Path(self.tmp.name) / "Orchard-Test-0.4"
        folder.mkdir()
        self.b.rows.append({"id": "a", "version": "0.4", "ref": "main", "state": "done", "created": "x", "output": str(folder), "job": 0})
        self.assertTrue(self.b.view()["builds"][0]["folder"])
        opened = []
        had = getattr(os, "startfile", None)
        os.startfile = opened.append
        try:
            self.b.open_folder("a")
            self.assertEqual(opened, [str(folder)])
            with self.assertRaises(ValueError):
                self.b.open_folder("b")
            whole = app.App.__new__(app.App)
            whole.builds = self.b
            go = whole.actions()["/api/builds/folder"]
            with self.assertRaisesRegex(ValueError, "window on the PC"):
                go({"id": "a", "_from": "the phone (you@example.com)"})
            go({"id": "a", "_from": "the window"})
            self.assertEqual(len(opened), 2)
        finally:
            if had is None:
                del os.startfile
            else:
                os.startfile = had


class ReleaseTests(Base):
    """A game built from what its release file names (`releaseFile`), never from a branch."""
    def setUp(self):
        super().setUp()
        self.file = Path(self.tmp.name) / "orchard.json"
        self.game = {"name": "Orchard", "repo": "example/orchard", "releaseFile": str(self.file),
                     "kinds": [{"name": "Build (does not publish)", "note": "For looking at only."}]}
        self.engine.cfg.builds = {"projects": [HARBOR, self.game]}
        self.machine(can=(("Orchard", "Build (does not publish)"),))

    def write(self, version="1.4", branch="release/1.4", commit=OTHER, **more):
        self.file.write_text(json.dumps({"version": version, "branch": branch, "commit": commit, **more}), encoding="utf-8")

    def add(self, **over):
        return self.b.add({"project": "Orchard", "kind": "Build (does not publish)", "at": NOW.isoformat(), **over})

    def test_builds_exactly_the_commit_the_file_names_when_the_build_starts(self):
        self.write()
        card = self.card("Orchard")
        self.assertEqual((card["can"], card["released"], card["release"], card["kinds"][0]["note"]), (True, True, "1.4", "For looking at only."))
        row = self.add()
        self.write("1.5", "release/1.5", SHA)       # a newer release before it starts
        self.b.tick(NOW)
        row = self.b.rows[0]
        self.assertEqual((row["version"], row["ref"], row["sha"], row["state"]), ("1.5", "release/1.5", SHA, "queued"))
        job = self.m.job(row["job"])
        self.assertEqual((job["sha"], job["repo"], job["params"]), (SHA, "example/orchard",
                         {"project": "Orchard", "kind": "Build (does not publish)", "version": "", "tests": ""}))
        self.assertFalse([x for x in self.gh.asked if "orchard" in x], "GitHub is not asked for a branch or a tag of it")
        self.b.cancel(row["id"])
        self.write("1.6")
        self.assertEqual(self.b.retry(row["id"])["version"], "1.6", "build again means the release of now")

    def test_a_request_cannot_choose_what_is_built(self):
        self.write()
        for over in ({"version": "1.3"}, {"ref": "main"}, {"ref": SHA}):
            with self.assertRaisesRegex(ValueError, "last release"):
                self.add(**over)
        self.add(releaseFile=str(Path(self.tmp.name) / "other.json"), commit=SHA)
        self.b.tick(NOW)
        self.assertEqual(self.b.rows[0]["sha"], OTHER)

    def test_no_file_or_a_wrong_one_turns_the_button_off_and_says_why(self):
        def said():
            card = self.card("Orchard")
            self.assertFalse(card["can"])
            self.assertNotIn(self.tmp.name, json.dumps(card), "never the path")
            with self.assertRaisesRegex(ValueError, "Orchard cannot be built"):
                self.add()
            return card["why"]
        self.assertIn("No release is recorded yet", said())
        for text, part in (("", "JSON"), ("[1]", "JSON"), ("{" * 3000, "JSON"), (" " * 5000 + "{}", "too large"), ("{}", "version")):
            self.file.write_text(text)
            self.assertIn(part, said())
        self.file.write_bytes(b"\xff\xfe\x00")
        self.assertIn("JSON", said())
        for bad, part in (({"version": 14}, "version"), ({"version": "1.4\n"}, "version"), ({"version": "1.4; x"}, "version"), ({"version": "1.2.3.4.5"}, "version"),
                          ({"branch": "../x"}, "branch"), ({"branch": "-x"}, "branch"), ({"branch": "a b"}, "branch"), ({"branch": "main\n"}, "branch"),
                          ({"branch": SHA}, "branch"), ({"branch": None}, "branch"), ({"commit": "b" * 39}, "commit"), ({"commit": "b" * 40 + "\n"}, "commit"),
                          ({"commit": "main"}, "commit"), ({"commit": ["b" * 40]}, "commit")):
            self.write(**bad)
            self.assertIn(f"the {part} is not", said())
        self.file.unlink()
        self.file.mkdir()
        self.assertIn("cannot be read", said())

    def test_a_release_that_went_wrong_before_the_start_ends_the_build(self):
        self.write()
        self.add()
        self.file.write_text("{}")
        self.b.tick(NOW)
        self.assertEqual((self.b.rows[0]["state"], self.b.rows[0]["job"]), ("failed", 0))
        self.assertIn("release file is not valid", self.b.rows[0]["reason"])

    def test_the_setting_itself(self):
        for bad in ("orchard.json", "../orchard.json", 7, "", str(self.file) + ".txt", "//server/share/x.json"):
            self.engine.cfg.builds = {"projects": [{**self.game, "releaseFile": bad}]}
            self.assertIn("`releaseFile` is the full path", games.read(self.engine.cfg)[0]["disabled"])
        for kind in ({"name": "Installer", "workflow": "x.yml"}, ):
            self.engine.cfg.builds = {"projects": [{**self.game, "kinds": [kind]}]}
            self.assertIn("your own machines", games.read(self.engine.cfg)[0]["disabled"])
        # A kind whose command takes the version gets the release's.
        self.write()
        self.engine.cfg.builds = {"projects": [{**self.game, "kinds": [{**self.game["kinds"][0], "version": "required"}]}]}
        self.add()
        self.b.tick(NOW)
        self.assertEqual(self.m.job(self.b.rows[0]["job"])["params"]["version"], "1.4")

    def test_a_private_one_shows_its_release_and_its_reason_and_nothing_else(self):
        self.write()
        self.engine.cfg.builds["projects"][1] = {**self.game, "engine": "Secret engine", "branch": "hidden-branch", "buildWhenPrivate": True}
        self.add()
        self.b.tick(NOW)
        p = portal.Portal(lambda: {"project": "Harbor", "repo": "example/harbor", "builds": self.b.view(), "machines": self.m.view(),
                                   "log": [{"at": "", "line": x} for x in self.logs]}, {"users": [], "live": None}, state_dir=self.tmp.name, job_log=lambda job: "a log")
        p.privacy = portal.Privacy({"Orchard": "summary"}, None)

        def seen():
            text = json.dumps(p.summary())
            for secret in ("release/1.4", OTHER[:10], "Secret engine", "hidden-branch", "example/orchard", "orchard.json", Path(self.tmp.name).name):
                self.assertNotIn(secret, text)
            return next(g for g in p.summary()["games"] if g["name"] == "Orchard")
        self.assertEqual((seen()["can"], seen()["release"]), (True, "1.4"))
        self.assertTrue(p.log_hidden(self.b.rows[0]["job"]))
        self.file.unlink()
        self.assertEqual((seen()["can"], seen()["why"]), (False, "No release is recorded yet: its release file is missing."))
        self.engine.cfg.builds["projects"][1]["disabled"] = "The build box is not set up yet."
        self.assertEqual(seen()["why"], "The build box is not set up yet.")


class GitHubBuildTests(Base):
    RUNS = "repos/example/lantern/actions/workflows/installer.yml/runs"

    def start(self, **over):
        self.gh.rows[self.RUNS] = {"workflow_runs": [{"id": 5}]}
        self.b.add({"project": "Lantern", "version": "1.2", "at": NOW.isoformat(), **over})
        self.b.tick(NOW)
        return self.b.rows[0]

    def look(self, row, at=NOW, **run):
        if run:
            self.gh.rows["repos/example/lantern/actions/runs/9"] = {"id": 9, "head_sha": OTHER, **run}
        self.b._asked.clear()
        self.b.tick(at)
        return row

    def test_dispatch_follow_and_download(self):
        self.engine.machines = None                 # GitHub's own machines need none of ours
        row = self.start()
        self.assertEqual(self.gh.sent, [("repos/example/lantern/actions/workflows/installer.yml/dispatches", "POST",
                                         {"ref": "refs/heads/main", "inputs": {"version": "1.2", "sign": "false", "from": "main"}})])
        self.assertEqual((row["state"], row["machine"]), ("queued", "GitHub"))
        self.look(row)
        self.assertNotIn("run", row, "a run from before is not this build")
        self.gh.rows[self.RUNS] = {"workflow_runs": [{"id": 12}, {"id": 9}, {"id": 5}]}
        self.look(row, status="in_progress", run_started_at="2026-11-11T22:01:00Z")
        self.assertEqual((row["state"], row["run"], row["sha"]), ("running", 9, OTHER))
        self.gh.rows["repos/example/lantern/actions/runs/9/artifacts"] = {"artifacts": [{"id": 3, "name": "Lantern-setup"}, {"id": 4, "name": "old", "expired": True}]}
        self.look(row, status="completed", conclusion="success", updated_at="2026-11-11T22:09:00Z")
        self.assertEqual((row["state"], row["finished"]), ("done", "2026-11-11T22:09:00Z"))
        shown = portal.summary({"builds": self.b.view()})["builds"][0]
        self.assertEqual(shown["links"], [{"label": "Lantern-setup", "url": "https://github.com/example/lantern/actions/runs/9/artifacts/3"}])
        self.assertEqual(len(self.gh.sent), 1, "started once")
        self.assertFalse(any("releases" in p for p in self.gh.asked), "it publishes nothing")

    def test_failed_stopped_and_never_seen(self):
        row = self.start()
        self.gh.rows[self.RUNS] = {"workflow_runs": [{"id": 9}, {"id": 5}]}
        self.look(row, status="completed", conclusion="timed_out")
        self.assertEqual((row["state"], row["reason"]), ("failed", "The workflow on GitHub ended with: timed out."))
        self.b.rows.clear()
        row = self.start(version="")
        self.assertEqual(self.gh.sent[-1][2]["inputs"], {"sign": "false", "from": "main"}, "an empty version is left out")
        self.b.cancel(row["id"])                    # before the run is known: it is stopped as soon as it is
        self.gh.rows[self.RUNS] = {"workflow_runs": [{"id": 9}, {"id": 5}]}
        self.look(row, status="queued")
        self.assertEqual(self.gh.sent[-1][0], "repos/example/lantern/actions/runs/9/cancel")
        self.look(row, status="completed", conclusion="cancelled")
        self.assertEqual(row["state"], "cancelled")
        self.b.rows.clear()
        row = self.start()
        self.look(row, at=NOW + timedelta(days=9000))
        self.assertEqual(row["state"], "failed")
        self.assertIn("no run appeared", row["reason"])

    def test_no_such_workflow(self):
        self.b.add({"project": "Lantern", "at": NOW.isoformat()})
        self.b.tick(NOW)
        self.assertEqual(self.b.rows[0]["state"], "failed")
        self.assertIn("no workflow installer.yml", self.b.rows[0]["reason"])


class PublishTests(Base):
    projects = [HARBOR, {**ORCHARD, "publish": {"to": "github", "keep": 2}}]

    def done(self, project="Orchard", kind="Test"):
        folder = Path(self.tmp.name) / f"{project}-out"
        folder.mkdir()
        (folder / "game.exe").write_text("x")
        self.b.rows.append({"id": project, "project": project, "kind": kind, "repo": f"example/{project.lower()}", "version": "0.4", "ref": "main", "sha": SHA, "state": "done",
                            "created": "x", "finished": "2026-11-11T22:00:00+00:00", "output": str(folder), "job": 0})

    def test_off_unless_a_game_turns_it_on_and_never_where_players_look(self):
        self.done("Harbor", "Release")
        self.b._publish_next()
        self.assertIsNone(self.b._publishing)
        self.done()
        self.gh.rows["repos/example/orchard"] = {"private": False}
        self.b._publish_next()
        self.b._publishing.join(20)
        self.assertEqual(self.b.rows[1]["publish"], "skipped")
        self.assertIn("players would see it", self.b.rows[1]["publish_reason"])
        self.assertEqual(self.gh.sent, [])

    def test_two_kinds_are_two_releases(self):
        pub = publish.Publisher(self.gh, "example/orchard")
        self.assertEqual(pub.tag({"kind": "Test Demo", "version": "0.4", "sha": SHA}), "build-test-demo-0.4-" + SHA[:10])
        self.assertEqual(pub.tag({"kind": "Test", "version": "", "sha": SHA}), "build-test-" + SHA[:10])
        self.assertEqual(pub.tag({"version": "0.4.9", "sha": SHA}), "build-0.4.9-" + SHA[:10])
        self.assertTrue(pub.public.__doc__ and publish.Publisher(SimpleNamespace(api=lambda *a, **k: None), "a/b").public(), "not knowing counts as public")


# ---- the machine's side ----
def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=you@example.com", "-c", "commit.gpgsign=false", *args], cwd=folder, check=True, capture_output=True)


class Talk:
    def __init__(self):
        self.log = []

    def call(self, path, body, timeout=30):
        if path == "/v1/log":
            self.log.append(body["text"])
        return {}


MAKE = "import sys, pathlib; out = pathlib.Path(sys.argv[1]); out.mkdir(); (out / 'game.txt').write_text(' '.join(sys.argv[2:]))"


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / "remote" / "example" / "orchard"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-q")
        (self.repo / "readme.txt").write_text("one")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "one")
        self.sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True).stdout.strip()
        self.kind = {"name": "Test", "commands": [[sys.executable, "-c", MAKE, "{out}", "{version}", "{sha}", "{engine}"]], "heavy": False, "minFreeGB": 0}
        self.entry = {"name": "Orchard", "repoUrl": str(self.repo), "engine": "D:/UE_5.8", "lfs": False, "kinds": [self.kind]}
        self.cfg = {"machine": "NODE-01", "workRoot": str(self.root / "work"), "repoUrl": "https://github.com/example/harbor.git", "heavyLeaseFile": "",
                    "buildsDir": str(self.root / "builds"), "uploadBuilds": False, "recipes": ["checkout-only"], "projects": [self.entry]}
        self.talk = Talk()

    def tearDown(self):
        self.tmp.cleanup()

    def job(self, **over):
        params = {"project": "Orchard", "kind": "Test", "version": "0.4", "tests": "", **over.pop("params", {})}
        return {"id": 7, "recipe": "build", "repo": "example/orchard", "sha": self.sha, "params": params, "timeout_minutes": 5, "round": True, **over}

    def run_job(self, **over):
        return node_worker.Job(self.talk, self.cfg, self.job(**over), lambda line: None).run()

    def test_says_what_it_builds_and_never_how(self):
        self.assertEqual(node_worker.can_build(self.cfg), [{"project": "Orchard", "kind": "Test", "heavy": False, "tests": False}])
        self.assertEqual(node_worker.can_build({k: v for k, v in self.cfg.items() if k != "projects"}), [])
        self.assertGreaterEqual(int(node_worker.VERSION), 12)
        self.assertEqual(node_worker.repo_name("git@github.com:example/Harbor.git"), "example/harbor")
        self.assertEqual(node_worker.repo_name("https://github.com/example/Harbor"), "example/harbor")

    def test_a_kind_can_say_it_is_not_safe_twice(self):
        self.kind["repeat"] = False
        self.assertEqual(node_worker.can_build(self.cfg), [{"project": "Orchard", "kind": "Test", "heavy": False, "tests": False, "repeat": False}])

    def test_a_job_that_was_taken_back_stops_here(self):
        sent = []

        def gone(path, body, timeout=30):
            sent.append((path, body))
            raise RuntimeError("HTTP 409: That job is not running on this machine")
        self.talk.call = gone
        job = node_worker.Job(self.talk, self.cfg, self.job(run="abc"), lambda line: None)
        with self.assertRaises(RuntimeError):
            job.post("/v1/heartbeat", {"waiting": False})
        self.assertEqual(sent, [("/v1/heartbeat", {"job_id": 7, "run": "abc", "waiting": False})])
        self.assertTrue(job.gone and job.cancelled)

    def test_the_hold_file_takes_no_new_work(self):
        hold = self.root / "in-use"
        cfg = {**self.cfg, "holdFile": str(hold)}
        with patch.object(node_worker, "on_battery", return_value=False):
            self.assertNotIn("hold_file", node_worker.stats(cfg))
            hold.write_text("")
            st = node_worker.stats(cfg)
            self.assertEqual((st["paused"], st["hold_file"]), (True, True))
            hold.unlink()
            self.assertNotIn("hold_file", node_worker.stats(cfg))
        self.assertFalse(node_worker.in_use(self.cfg))

    def test_battery_and_comes_and_goes_are_reported(self):
        with patch.object(node_worker, "on_battery", return_value=True):
            st = node_worker.stats({**self.cfg, "comesAndGoes": True, "workOnBattery": False})
        self.assertEqual((st["on_battery"], st["roams"], st["battery_ok"]), (True, True, False))

    def test_refuses_what_its_own_settings_do_not_list(self):
        for over, said in (({"params": {"project": "Lantern"}}, "do not list Lantern"), ({"params": {"kind": "Release"}}, "do not list Orchard Release"),
                           ({"params": {"project": ""}}, "do not list"), ({"repo": "example/other"}, "another repository"), ({"repo": ""}, "another repository"),
                           ({"params": {"commands": [["calc"]]}}, "does not take"), ({"params": {"version": ["1"]}}, "does not take"),
                           ({"params": {"version": "1.0 & calc"}}, "one to four numbers"), ({"params": {"version": ""}}, "needs a version"),
                           ({"params": {"tests": "full"}}, "no extra tests"), ({"params": {"tests": "more"}}, "no extra tests"),
                           ({"params": None}, "does not take"), ({"sha": "main"}, "no valid commit")):
            job = self.job()
            job.update(over if over.get("params", 1) is None else {k: v for k, v in over.items() if k != "params"})
            if over.get("params"):
                job["params"].update(over["params"])
            code, summary, _ = node_worker.Job(self.talk, self.cfg, job, lambda line: None).run()
            self.assertEqual(code, 2, over)
            self.assertIn(said, summary, over)
        self.assertFalse((self.root / "work").exists(), "nothing was fetched")
        self.assertEqual(node_worker.Job(self.talk, {**self.cfg, "projects": []}, self.job(), print).run()[0], 2)

    def test_a_bad_entry_is_named_and_not_offered(self):
        def wrong(entry=None, **kind):
            made, said = node_worker.read_projects({**self.cfg, "projects": [{**self.entry, "kinds": [{**self.kind, **kind}], **(entry or {})}]})
            self.assertEqual(made, {}, (entry, kind))
            return said[0]
        self.assertIn("list of commands", wrong(commands="powershell build.ps1"))
        self.assertIn("list of commands", wrong(commands=["powershell", "build.ps1"]))
        self.assertIn("unknown placeholder {branch}", wrong(commands=[["x", "{out}", "{branch}"]]))
        self.assertIn("can only use {engine}", wrong(commands=[["{version}", "{out}"]]))
        self.assertIn("where the files go", wrong(commands=[["x"]]))
        self.assertIn("no `engine`", wrong({"engine": ""}))
        for path in ("../x", "C:/x", "/x", "", ".git", "-x"):
            self.assertIn("inside the checkout", wrong(output=[path]), path)
            self.assertIn("inside the checkout", wrong({"keep": [path]}), path)
        self.assertIn("`repoUrl`", wrong({"repoUrl": "example/orchard"}))
        self.assertIn("`repoUrl`", wrong({"repoUrl": "--upload-pack=x/y"}))
        self.assertIn("own checkout", wrong({"checkoutName": "harbor"}))
        self.assertIn("plain folder name", wrong({"checkoutName": "../x"}))
        self.assertIn("full path", wrong({"buildsDir": "builds"}))
        made, said = node_worker.read_projects({**self.cfg, "projects": [self.entry, {**self.entry, "name": "Lantern", "checkoutName": "build-Orchard"}]})
        self.assertEqual(list(made), ["Orchard"])
        self.assertIn("shares a checkout folder", said[0])

    def test_builds_from_a_clean_checkout_of_the_commit(self):
        code, summary, _ = self.run_job()
        self.assertEqual((code, summary), (0, f"Packaged to {self.root / 'builds' / 'Orchard-Test-0.4'} on NODE-01"), "".join(self.talk.log))
        self.assertEqual(builds._out_from(summary), str(self.root / "builds" / "Orchard-Test-0.4"))
        self.assertEqual((self.root / "builds" / "Orchard-Test-0.4" / "game.txt").read_text(), f"0.4 {self.sha} D:/UE_5.8")
        ws = self.root / "work" / "fletchery" / "build-Orchard"
        self.assertTrue((ws / "readme.txt").is_file())
        # What an earlier build left is gone, except a folder the entry keeps; a changed file is put back.
        for name in ("dist", "Intermediate"):
            (ws / name).mkdir()
            (ws / name / "old.txt").write_text("old")
        (ws / "readme.txt").write_text("changed")
        self.entry.update(keep=["Intermediate"])
        self.assertEqual(self.run_job()[1], f"Packaged to {self.root / 'builds' / ('Orchard-Test-0.4-' + self.sha[:10])} on NODE-01")
        self.assertEqual([(ws / "dist").exists(), (ws / "Intermediate" / "old.txt").exists(), (ws / "readme.txt").read_text()], [False, True, "one"])
        steps = [s["name"] for s in machines.parse_steps([("", line) for line in "".join(self.talk.log).splitlines() if machines.MARK.match(line)])]
        self.assertIn("Clean the checkout", steps)
        self.assertIn("Build", steps)

    def test_a_tools_folder_inside_the_checkout(self):
        """A script that wants its own work folder gets one with {checkout}: the tools stay, what a build left there does not."""
        make = ("import sys, pathlib, uuid; t = pathlib.Path(sys.argv[1]); (t / 'bin').mkdir(parents=True, exist_ok=True); "
                "n = t / 'bin' / 'uses.txt'; n.write_text((n.read_text() if n.exists() else '') + 'x'); "
                "s = t / ('build-' + uuid.uuid4().hex); s.mkdir(); (s / 'game.bin').write_text(n.read_text())")
        self.kind.update(name="Build (does not publish)", commands=[[sys.executable, "-c", make, "{checkout}/.tools"]], output=[".tools/build-*/game.bin"])
        self.entry["keep"] = [".tools/bin"]
        for uses in ("x", "xx"):
            code, summary, _ = self.run_job(params={"kind": "Build (does not publish)", "version": ""})
            self.assertEqual(code, 0, "".join(self.talk.log))
            self.assertEqual((Path(builds._out_from(summary)) / "game.bin").read_text(), uses)
        tools = self.root / "work" / "fletchery" / "build-Orchard" / ".tools"
        self.assertEqual(len(list(tools.glob("build-*"))), 1, "the first build's folder was cleaned away")

    def test_a_link_out_of_the_checkout_is_removed_and_never_followed(self):
        self.assertEqual(self.run_job()[0], 0)
        ws, outside = self.root / "work" / "fletchery" / "build-Orchard", self.root / "outside"
        outside.mkdir()
        (outside / "precious.txt").write_text("keep me")
        (ws / "deep").mkdir()
        link = ws / "deep" / "link"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
        else:
            link.symlink_to(outside, target_is_directory=True)
        self.assertTrue(node_worker.is_link(link))
        with self.assertRaisesRegex(ValueError, "is a link"):
            node_worker.collect_output(ws, ["deep/link"], self.root / "o1")
        self.assertEqual(node_worker.collect_output(ws, ["readme.txt", "deep"], self.root / "o2"), 1, "the folder is copied without its link")
        self.assertEqual(self.run_job()[0], 0)
        self.assertFalse(link.exists() or (ws / "deep").exists())
        self.assertEqual((outside / "precious.txt").read_text(), "keep me")

    def test_files_from_the_checkout_env_and_tests_first(self):
        write = "import os, pathlib, sys; pathlib.Path('dist').mkdir(); pathlib.Path('dist', 'a.zip').write_text(os.environ['GAME'] + pathlib.Path('t.txt').read_text())"
        self.entry["buildsDir"] = str(self.root / "elsewhere")
        self.kind.update(commands=[[sys.executable, "-c", write]], testCommands=[[sys.executable, "-c", "open('t.txt', 'w').write('tested')"]],
                         env={"GAME": "{version}-"}, output=["dist/*.zip"])
        code, summary, _ = self.run_job(params={"tests": "full", "version": ""})
        self.assertEqual(code, 0, summary + "".join(self.talk.log))
        self.assertEqual((self.root / "elsewhere" / f"Orchard-Test-{self.sha[:10]}" / "a.zip").read_text(), "-tested")

    def test_a_failed_build_leaves_no_half_and_an_empty_one_is_no_build(self):
        self.kind["commands"] = [[*self.kind["commands"][0][:-1]], [sys.executable, "-c", "raise SystemExit(3)"]]
        self.assertEqual(self.run_job()[:2], (3, "Build 2 of 2 failed (exit 3)"))
        self.assertEqual(list((self.root / "builds").iterdir()), [])
        self.kind["commands"] = [[sys.executable, "-c", "pass", "{out}"]]
        self.assertEqual(self.run_job()[:2], (1, "No build: the commands finished but made no files"))

    def test_a_full_drive_stops_it_before_it_starts(self):
        self.kind["minFreeGB"] = 10 ** 9
        code, summary, _ = self.run_job()
        self.assertEqual(code, 1)
        self.assertRegex(summary, r"^Not started: .+ GB free and this build needs 1e\+09 GB$")
        self.assertFalse((self.root / "work" / "fletchery").exists())

    def test_only_a_heavy_build_takes_the_queue(self):
        asked = []
        real = node_worker.Job.take_turn
        node_worker.Job.take_turn = lambda job: asked.append(job.cfg["project"])
        try:
            self.assertEqual(self.run_job()[0], 0)
            self.assertEqual(asked, [])
            self.kind["heavy"] = True
            self.assertEqual(self.run_job()[0], 0)
            self.assertEqual(asked, ["Orchard"])
        finally:
            node_worker.Job.take_turn = real

    def test_a_program_beside_the_worker_is_named_in_full(self):
        """Windows also looks in the current folder, and answers with a path from there. The command runs somewhere else."""
        with patch.object(node_worker.shutil, "which", return_value=os.path.join(".", "tool.exe")):
            self.assertEqual(node_worker._program("tool", Path("elsewhere")), os.path.abspath("tool.exe"))

    def test_the_program_is_looked_up_never_a_shell_line(self):
        plan = {"project": {"cfg": {"engine": "E"}}, "version": "1.0", "tests": False, "kind": {"tests": [], "commands": [["./gradlew.bat", "a b & c", "{version}"], ["git", "x"]]}}
        steps = node_worker.build_steps(plan, Path("ws"), Path("out"), SHA)
        self.assertEqual(steps[0], ("Build 1 of 2", [str(Path("ws") / "./gradlew.bat"), "a b & c", "1.0"]))
        self.assertTrue(Path(steps[1][1][0]).is_absolute())


class PrivateTests(Base):
    """A game marked `detail: summary`."""
    PRIVATE = {"name": "Lantern", "repo": "example/lantern", "engine": "Secret engine", "branch": "hidden-branch", "kinds": [{"name": "Test", "version": "required"}]}

    def page(self, allowed=False, hide="Lantern"):
        self.engine.cfg.builds = {"projects": [HARBOR, ORCHARD, {**self.PRIVATE, "buildWhenPrivate": allowed}]}
        self.machine(can=(("Orchard", "Test"), ("Lantern", "Test")))
        if not self.b.rows:
            self.b.add({"project": "Lantern", "kind": "Test", "version": "0.4", "ref": "secret-ref", "at": NOW.isoformat()})
            self.add()
            self.b.tick(NOW)
        status = lambda: {"project": "Harbor", "repo": "example/harbor", "builds": self.b.view(), "machines": self.m.view(),   # noqa: E731
                          "log": [{"at": "", "line": x} for x in self.logs]}
        return portal.Portal(status, {"users": [], "live": None}, state_dir=self.tmp.name, job_log=lambda job: "a log") if not hide else self.hidden(status, hide)

    def hidden(self, status, name):
        p = portal.Portal(status, {"users": [], "live": None}, state_dir=self.tmp.name, job_log=lambda job: "a log")
        p.privacy = portal.Privacy({name: "summary"}, None)
        return p

    def test_leaks_nothing_and_takes_no_orders(self):
        p = self.page()
        text = json.dumps(p.summary())
        for secret in ("secret-ref", "Secret engine", "hidden-branch", "example/lantern"):
            self.assertNotIn(secret, text)
        got = p.summary()
        self.assertEqual([x["project"] for x in got["builds"]], ["Orchard"])
        self.assertEqual([j["project"] for j in got["jobs"]], ["Orchard"])
        card = next(g for g in got["games"] if g["name"] == "Lantern")
        self.assertEqual((card["can"], card["private"], card["repo"], card["kinds"]), (False, True, "", []))
        hidden, mine = self.b.rows
        for path, data, off in (("/api/builds/add", {"project": "Lantern", "kind": "Test"}, True), ("/api/builds/add", {"project": "lantern"}, True),
                                ("/api/builds/cancel", {"id": hidden["id"]}, True), ("/api/builds/retry", {"id": hidden["id"]}, True),
                                ("/api/jobs/cancel", {"id": hidden["job"]}, True), ("/api/builds/cancel", {"id": mine["id"]}, False),
                                ("/api/builds/add", {"project": "Orchard", "kind": "Test"}, False), ("/api/jobs/retry", {"id": mine["job"]}, False)):
            self.assertEqual(p.off_limits(path, data), off, (path, data))
        self.assertTrue(p.log_hidden(hidden["job"]))
        self.assertFalse(p.log_hidden(mine["job"]))
        self.assertTrue(p.log_hidden(999), "a job it cannot place stays hidden")

    def test_allowed_builds_show_a_state_and_take_orders_but_still_leak_nothing(self):
        p = self.page(allowed=True)
        got = p.summary()
        text = json.dumps(got)
        for secret in ("secret-ref", "Secret engine", "hidden-branch", "example/lantern"):
            self.assertNotIn(secret, text)
        row = next(x for x in got["builds"] if x["project"] == "Lantern")
        self.assertEqual((row["version"], row["state"], row["reason"], row["private"]), ("0.4", "queued", "", True))
        card = next(g for g in got["games"] if g["name"] == "Lantern")
        self.assertEqual((card["can"], card["kinds"][0]["name"]), (True, "Test"))
        hidden = self.b.rows[0]
        self.assertFalse(p.off_limits("/api/builds/add", {"project": "Lantern", "kind": "Test", "version": "0.5"}))
        self.assertFalse(p.off_limits("/api/builds/cancel", {"id": hidden["id"]}))
        self.assertTrue(p.log_hidden(hidden["job"]), "its log stays private")

    def test_the_profiles_own_project_hidden_leaves_the_others(self):
        p = self.page(hide="Harbor")
        self.b.rows.append({"id": "old", "version": "0.3.9", "ref": "staging", "state": "done", "created": "x", "output": ""})
        got = p.summary()
        self.assertEqual(sorted(x["project"] for x in got["builds"]), ["Lantern", "Orchard"])
        self.assertEqual((got["project"], got["repo"], got["log"]), ("", "", []))
        self.assertTrue(p.off_limits("/api/builds/retry", {"id": "old"}))
        self.assertTrue(p.off_limits("/api/builds/add", {"version": "0.4.0"}))
        self.assertFalse(p.off_limits("/api/builds/add", {"project": "Orchard", "kind": "Test"}))

    def test_the_work_list_names_the_game(self):
        self.page()
        status = {"project": "Harbor", "repo": "example/harbor", "builds": self.b.view(), "machines": self.m.view()}
        rows, _, _ = work.build(work.collect(None, status), privacy=portal.Privacy({"Lantern": "summary"}, None))
        self.assertEqual({(r["title"], r["project"], r["repo"]) for r in rows}, {("Orchard Test 0.4", "Orchard", "example/orchard"), ("Build 0.4", "Lantern", None)})
        got = push.marks({"builds": [{"id": "a", "project": "Orchard", "kind": "Test", "version": "0.4", "state": "done"}, {"id": "b", "version": "0.3.9", "state": "failed"}]})
        self.assertEqual([x["title"] for x in got.values()], ["Orchard Test 0.4 finished", "Build 0.3.9 failed"])


if __name__ == "__main__":
    unittest.main()

"""Scratch retention: real git repositories in temporary folders; nothing outside them is touched."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import scratch


def git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, env=env)
    if done.returncode:
        raise AssertionError(f"git {args}: {done.stderr}")
    return done.stdout.strip()


class ScratchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fletchery-scratch-")).resolve()
        self.addCleanup(scratch._remove_tree, self.tmp)
        # Rechecks use the same controlled process view as the initial pass in these fixtures.
        process_view = patch.object(scratch, "command_lines", return_value=[])
        process_view.start()
        self.addCleanup(process_view.stop)
        self.remote = self.tmp / "remote.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.host = self.tmp / "host"          # the main clone, outside the scratch root
        git(self.tmp, "clone", "-q", str(self.remote), str(self.host))
        (self.host / ".gitignore").write_text("Intermediate/\nBinaries/\nSaved/\nDerivedDataCache/\nnotes.local\n", encoding="utf-8")
        (self.host / "Source.cpp").write_text("int x;\n", encoding="utf-8")
        git(self.host, "add", "-A")
        git(self.host, "commit", "-q", "-m", "base")
        git(self.host, "push", "-q", "origin", "HEAD:main")
        git(self.host, "fetch", "-q", "origin")
        self.root = self.tmp / "scratch"
        self.root.mkdir()
        self.later = time.time() + 30 * 86400   # "now" for a pass: everything made here is 30 days idle

    def worktree(self, name, pushed=True):
        path = self.root / name
        git(self.host, "worktree", "add", "-q", "-b", "claude/" + name.replace("/", "-"), str(path), "origin/main")
        (path / "Work.cpp").write_text(f"int y; // {name}\n", encoding="utf-8")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "work")
        if pushed:
            git(path, "push", "-q", "origin", "HEAD:claude/" + name.replace("/", "-"))
            git(path, "fetch", "-q", "origin")
        for folder in ("Intermediate/Build", "Binaries/Win64", "Saved/Logs", "Saved/Cooked"):
            (path / folder).mkdir(parents=True)
            (path / folder / "big.bin").write_bytes(b"x" * 1000)
        return path

    def test_scoped_nested_project(self):
        import collector
        path = self.worktree("nested")
        other = self.worktree("dirty")
        (other / "Source.cpp").write_text("changed")
        for wt in (path, other):
            (wt / "ue").mkdir()
            (wt / "Intermediate").rename(wt / "ue" / "Intermediate")
        foreign = self.root / "foreign"
        git(self.tmp, "clone", "-q", str(self.remote), str(foreign))
        (foreign / "ue" / "Intermediate").mkdir(parents=True)
        policy = dict(repository=str(self.host), roots=[str(self.root)], engine="ue", mode="trim")
        with patch.object(time, "time", return_value=self.later):
            preview = collector.collect(policy, self.tmp / "state", False)
            self.assertEqual(len(preview["trimmed"]), 1, preview)
            self.assertTrue((path / "ue" / "Intermediate").exists())
            result = collector.collect(policy, self.tmp / "state", True)
        self.assertFalse(result["error"])
        self.assertFalse((path / "ue" / "Intermediate").exists())
        for wt in (foreign, other):
            self.assertTrue((wt / "ue" / "Intermediate").exists())

    def test_capture_rules_are_a_list(self):
        import collector
        with self.assertRaisesRegex(ValueError, "lists of rules"):
            collector.collect(dict(repository=str(self.host), roots=[str(self.root)], captures=str(self.root)),
                              self.tmp / "state", True)

    def test_scoped_unreadable_process(self):
        import collector
        with patch.object(scratch, "command_lines", side_effect=scratch.Blind("hidden", [], ["git"])):
            result = collector.collect(dict(repository=str(self.host), roots=[str(self.root)], mode="remove"),
                                       self.tmp, True)
        self.assertEqual(result["waiting"], "hidden")

    def run_pass(self, **kw):
        kw.setdefault("lines", [])
        kw.setdefault("now", self.later)
        return scratch.retain([str(self.root)], **kw)

    def reason(self, summary, path):
        return next(k["reason"] for k in summary["kept"] if k["path"] == str(path))

    def test_trim_deletes_only_regenerable_output(self):
        wt = self.worktree("feature")
        summary = self.run_pass(mode="trim")
        self.assertEqual(summary["error"], "")
        self.assertFalse((wt / "Intermediate").exists())
        self.assertFalse((wt / "Binaries").exists())
        self.assertFalse((wt / "Saved" / "Cooked").exists())
        self.assertTrue((wt / "Saved" / "Logs" / "big.bin").exists())
        self.assertTrue((wt / "Work.cpp").exists())
        self.assertEqual(summary["freed_bytes"], 3000)
        self.assertEqual(summary["removed"], [])

    def test_report_and_dry_run_change_nothing(self):
        wt = self.worktree("feature")
        for kw in ({"mode": "report"}, {"mode": "remove", "dry_run": True}):
            summary = self.run_pass(**kw)
            self.assertTrue((wt / "Intermediate" / "Build" / "big.bin").exists())
            self.assertEqual(summary["freed_bytes"], 0)
        self.assertEqual((len(summary["planned"]), summary["removed"]), (1, []))   # the dry run lists it

    def test_remove_clean_pushed_worktree_keeps_branch_and_logs(self):
        wt = self.worktree("done")
        backup = self.tmp / "backup"
        plan = self.tmp / "state" / "scratch-plan.json"
        day = 86400
        # Without a plan file nothing is ever moved, however often the pass runs.
        for _ in range(2):
            summary = self.run_pass(mode="remove", backup_dir=str(backup))
            self.assertTrue(wt.exists())
            self.assertIn("no plan file", self.reason(summary, wt))
        # Pass 1 lists it (and trims its build output); nothing moves.
        summary = self.run_pass(mode="remove", backup_dir=str(backup), plan_file=str(plan))
        self.assertEqual((summary["error"], len(summary["planned"]), summary["quarantined"]), ("", 1, []))
        self.assertTrue((wt / "Work.cpp").exists() and plan.exists())
        self.assertIn("listed for quarantine", self.reason(summary, wt))
        # An hour later is too soon; a day later it moves to quarantine, with a manifest, and git still knows it.
        summary = self.run_pass(mode="remove", plan_file=str(plan), now=self.later + 3600)
        self.assertTrue(wt.exists())
        summary = self.run_pass(mode="remove", backup_dir=str(backup), plan_file=str(plan), now=self.later + day + 60)
        self.assertEqual(summary["error"], "")
        self.assertFalse(wt.exists())
        moved = Path(summary["quarantined"][0]["to"])
        self.assertEqual(moved.parent, self.tmp / "fletchery-quarantine")
        self.assertTrue((moved / "Work.cpp").exists())
        manifest = __import__("json").loads((moved.parent / (moved.name + ".quarantine.json")).read_text())
        self.assertEqual((manifest["original"], manifest["git"]), (str(wt), True))
        self.assertIn(moved.name, git(self.host, "worktree", "list"))
        self.assertEqual(summary["removed"], [])
        # Six days in quarantine: still there. After seven: removed by git, branch and logs kept.
        summary = self.run_pass(mode="remove", plan_file=str(plan), now=self.later + 7 * day)
        self.assertTrue(moved.exists() and summary["removed"] == [])
        summary = self.run_pass(mode="remove", backup_dir=str(backup), plan_file=str(plan), now=self.later + 8 * day + 120)
        self.assertEqual(summary["error"], "")
        self.assertFalse(moved.exists())
        self.assertEqual(summary["removed"][0]["branch"], "claude/done")
        self.assertIn("claude/done", git(self.host, "branch", "--list", "claude/done"))
        self.assertEqual(len(list(backup.glob("*-done/big.bin"))), 1)
        self.assertNotIn(moved.name, git(self.host, "worktree", "list"))
        self.assertEqual(list(moved.parent.glob("*.quarantine.json")), [])

    def test_a_new_commit_or_work_in_quarantine_starts_over_or_stops_the_removal(self):
        wt = self.worktree("moving")
        plan = self.tmp / "scratch-plan.json"
        day = 86400
        self.run_pass(mode="remove", plan_file=str(plan))
        # A new pushed commit after the listing: it is a different worktree state, so it is listed afresh.
        (wt / "More.cpp").write_text("int z;\n", encoding="utf-8")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", "more")
        git(wt, "push", "-q", "origin", "HEAD:claude/moving")
        git(wt, "fetch", "-q", "origin")
        os.utime(wt / "More.cpp", (time.time() - day, time.time() - day))
        summary = self.run_pass(mode="remove", plan_file=str(plan), now=self.later + day + 60)
        self.assertTrue(wt.exists())
        self.assertEqual(len(summary["planned"]), 1)
        summary = self.run_pass(mode="remove", plan_file=str(plan), now=self.later + 2 * day + 120)
        moved = Path(summary["quarantined"][0]["to"])
        # Someone works in the quarantined copy: it is never removed while that work is only there.
        (moved / "late.txt").write_text("late\n", encoding="utf-8")
        summary = self.run_pass(mode="remove", plan_file=str(plan), now=self.later + 20 * day)
        self.assertTrue((moved / "late.txt").exists())
        self.assertEqual(summary["removed"], [])
        self.assertTrue(any("In quarantine; not removed" in k["reason"] for k in summary["kept"]))
        # A manifest this module did not write (a person's quarantine) is never purged.
        other = moved.parent / "20260101-000000-by-hand"
        other.mkdir()
        (moved.parent / (other.name + ".quarantine.json")).write_text(
            '{"entry": "20260101-000000-by-hand", "by": "a person", "purgeAfter": 1, "git": false}', encoding="utf-8")
        self.run_pass(mode="remove", plan_file=str(plan), now=self.later + 40 * day)
        self.assertTrue(other.exists())

    @unittest.skipUnless(os.name == "nt", "junctions are a Windows thing")
    def test_a_junction_added_in_quarantine_stops_the_removal(self):
        """`git worktree remove` empties what a junction points to, so such a worktree is never handed to git."""
        self.worktree("linked")
        plan = self.tmp / "scratch-plan.json"
        day = 86400
        self.run_pass(mode="remove", plan_file=str(plan))
        moved = Path(self.run_pass(mode="remove", plan_file=str(plan), now=self.later + day + 60)["quarantined"][0]["to"])
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(moved / "link"), str(outside)], check=True, capture_output=True)
        summary = self.run_pass(mode="remove", plan_file=str(plan), now=self.later + 20 * day)
        self.assertEqual(summary["removed"], [])
        self.assertTrue((outside / "keep.txt").exists())
        self.assertTrue(any("links to other folders" in k["reason"] for k in summary["kept"]))
        os.rmdir(moved / "link")

    def test_standing_build_slots_and_the_quarantine_are_never_entered(self):
        slots = self.root / "build-slots"
        slots.mkdir()
        wt = self.root / "build-slots" / "slot-1"
        git(self.host, "worktree", "add", "-q", "--detach", str(wt), "origin/main")
        (wt / "Intermediate").mkdir()
        (wt / "Intermediate" / "big.bin").write_bytes(b"x" * 100)
        summary = self.run_pass(mode="remove", plan_file=str(self.tmp / "p.json"))
        self.assertTrue((wt / "Intermediate" / "big.bin").exists())
        self.assertEqual(summary["planned"], [])

    def passes(self, days=(0, 2, 4), **kw):
        """Several passes of the full cycle; every path that any of them listed, moved, trimmed or removed."""
        touched = []
        for day in days:
            summary = self.run_pass(mode="remove", plan_file=str(self.tmp / "plan.json"), now=self.later + day * 86400, **kw)
            self.assertEqual(summary["error"], "")
            touched += [x["path"] for k in ("planned", "quarantined", "trimmed", "removed") for x in summary[k]]
        return touched, summary

    def test_a_quarantine_with_another_name_is_left_as_it_is(self):
        """An older version or a person named it. What it holds is due for everything, and nothing touches it."""
        inside = self.worktree("harbor-quarantine/20261120-010101-film")
        itself = self.worktree("Orchard-Quarantine")
        beside = self.tmp / "harbor-quarantine" / "20261120-010101-dock"
        beside.parent.mkdir()
        git(self.host, "worktree", "move", str(self.worktree("dock")), str(beside))
        (beside.parent / (beside.name + scratch.MANIFEST)).write_text(__import__("json").dumps(
            {"entry": beside.name, "original": "x", "by": scratch.BY, "purgeAfter": self.later - 86400}), encoding="utf-8")
        done = self.worktree("finished")
        touched, summary = self.passes(days=(0, 2, 20))
        self.assertEqual({p for p in touched if "finished" not in p}, set())
        self.assertFalse(done.exists())                          # the same passes did retire an ordinary worktree
        for wt in (inside, itself, beside):
            self.assertTrue((wt / "Intermediate" / "Build" / "big.bin").exists(), wt)
        self.assertIn("keep list", self.reason(summary, itself))

    def test_the_quarantine_folder_can_be_named(self):
        held = self.root / "held for later"                       # inside the root, with a name nothing recognises
        wt = self.worktree("finished")
        touched, _ = self.passes(quarantine_dir=str(held))
        moved = [p for p in held.iterdir() if p.is_dir()]
        self.assertEqual([p.name.split("-", 2)[2] for p in moved], ["finished"])
        self.assertEqual(set(touched), {str(wt), *(str(wt / d) for d in ("Intermediate", "Binaries", "Saved\\Cooked" if os.name == "nt" else "Saved/Cooked"))})
        self.assertFalse((self.tmp / scratch.QUARANTINE_NAME).exists())
        _, summary = self.passes(days=(20,), quarantine_dir=str(held))
        self.assertEqual([x["path"] for x in summary["removed"]], [str(moved[0])])      # and its time runs there

    def test_unpushed_dirty_untracked_and_unique_ignored_are_kept_for_a_person(self):
        unpushed = self.worktree("unpushed", pushed=False)
        dirty = self.worktree("dirty")
        (dirty / "Source.cpp").write_text("int z;\n", encoding="utf-8")
        untracked = self.worktree("untracked")
        (untracked / "New.cpp").write_text("new\n", encoding="utf-8")
        ignored = self.worktree("ignored")
        (ignored / "notes.local").write_text("only copy\n", encoding="utf-8")
        summary = self.run_pass(mode="remove")
        self.assertEqual(summary["removed"], [])
        for path, word in ((unpushed, "unpushed"), (dirty, "uncommitted"), (untracked, "uncommitted"), (ignored, "unique ignored")):
            self.assertTrue((path / "Work.cpp").exists())
            self.assertIn(word, self.reason(summary, path))
            self.assertFalse((path / "Intermediate").exists())   # still trimmed
        self.assertEqual({Path(a["path"]).name for a in summary["attention"]}, {"unpushed", "dirty", "untracked", "ignored"})

    def test_locked_and_nested_worktrees_are_kept(self):
        locked = self.worktree("locked")
        git(self.host, "worktree", "lock", str(locked))
        outer = self.worktree("outer")
        git(self.host, "worktree", "add", "-q", "-b", "claude/inner", str(outer / "Saved" / "inner"), "origin/main")
        summary = self.run_pass(mode="remove")
        self.assertEqual(summary["removed"], [])
        self.assertIn("locked", self.reason(summary, locked))
        self.assertIn("another worktree lives inside", self.reason(summary, outer))
        self.assertTrue((outer / "Saved" / "inner" / "Source.cpp").exists())

    def test_clone_with_attached_worktree_is_only_trimmed(self):
        clone = self.root / "before"
        git(self.tmp, "clone", "-q", str(self.remote), str(clone))
        (clone / "Intermediate").mkdir()
        (clone / "Intermediate" / "big.bin").write_bytes(b"x" * 10)
        git(clone, "worktree", "add", "-q", "-b", "ias", str(self.root / "ias-attached"), "origin/main")
        (self.root / "ias-attached" / "New.cpp").write_text("in progress\n", encoding="utf-8")
        summary = self.run_pass(mode="remove")
        self.assertTrue((clone / "Source.cpp").exists())
        self.assertFalse((clone / "Intermediate").exists())
        self.assertIn("never removed", self.reason(summary, clone))
        self.assertTrue((self.root / "ias-attached" / "Source.cpp").exists())

    def test_busy_recent_keep_protected_and_plain_folders_are_untouched(self):
        busy = self.worktree("busy")
        kept = self.worktree("HarborArt")
        guarded = self.worktree("foreman")
        (guarded / "state").mkdir()
        plain = self.root / "notes"
        plain.mkdir()
        (plain / "Intermediate").mkdir()
        summary = self.run_pass(mode="remove", keep=["harborart", "rescue-*"], protected=[str(guarded / "state")],
                                lines=[f"unrealeditor.exe {str(busy).replace(os.sep, '/').lower()}/game.uproject"])
        self.assertEqual((summary["removed"], summary["trimmed"]), ([], []))
        self.assertIn("process", self.reason(summary, busy))
        self.assertIn("keep list", self.reason(summary, kept))
        self.assertIn("protected", self.reason(summary, guarded))
        self.assertIn("left alone", self.reason(summary, plain))
        recent = self.run_pass(mode="remove", now=time.time() + 3600)
        self.assertEqual((recent["removed"], recent["trimmed"]), ([], []))
        self.assertIn("Used", self.reason(recent, busy))

    def test_checkouts_inside_a_grouping_folder_are_found_but_not_deeper(self):
        (self.root / "wt").mkdir()
        nested = self.worktree("wt/petcorner")
        (self.root / "deep" / "er").mkdir(parents=True)
        deeper = self.worktree("deep/er/lost")
        (self.root / "HarborArt").mkdir()
        kept = self.worktree("HarborArt/owned")
        summary = self.run_pass(mode="trim", keep=["HarborArt"])
        self.assertFalse((nested / "Intermediate").exists())
        self.assertTrue((nested / "Work.cpp").exists())
        self.assertTrue((deeper / "Intermediate").exists())
        self.assertTrue((kept / "Intermediate").exists())
        self.assertIn("left alone", self.reason(summary, self.root / "deep"))

    def test_busy_match_needs_a_folder_boundary(self):
        self.assertTrue(scratch.named_by(Path("E:/s/round"), ['tail -f "e:/s/round/saved/logs/x.log"']))
        self.assertTrue(scratch.named_by(Path("E:/s/round"), ["bash /e/s/round/run.sh"]))
        self.assertFalse(scratch.named_by(Path("E:/s/round"), ["editor e:/s/round-2/game.uproject"]))
        self.assertTrue(scratch.named_by(Path("E:/s/town"), ["powershell drive.ps1 -log e:/s/town-logs/run.txt"]))
        self.assertFalse(scratch.named_by(Path("E:/s/town"), ["powershell drive.ps1 -log e:/s/town-logsx/run.txt"]))

    def test_deep_log_write_and_future_times_count_as_recent(self):
        wt = self.worktree("logging")
        log = wt / "Saved" / "Logs" / "big.bin"
        os.utime(log, (self.later - 600, self.later - 600))
        summary = self.run_pass(mode="remove")
        self.assertTrue((wt / "Intermediate").exists())
        self.assertIn("Used 0.2 h ago", self.reason(summary, wt))
        os.utime(log, (self.later + 9000, self.later + 9000))
        self.assertIn("Used 0.0 h ago", self.reason(self.run_pass(mode="remove"), wt))

    def test_urgent_trims_sooner_but_never_removes_sooner(self):
        wt = self.worktree("yesterday")
        at = time.time() + 5 * 3600
        self.assertEqual(self.run_pass(mode="remove", now=at)["trimmed"], [])
        self.assertEqual(scratch.TRIM_DIRS[-1], "Saved/ShaderDebugInfo")
        summary = self.run_pass(mode="remove", now=at, urgent=True)
        self.assertEqual(len(summary["trimmed"]), 3)
        self.assertTrue((wt / "Work.cpp").exists())

    def test_disposable_builds_and_tracked_build_folders(self):
        builds = self.root / "loadtimes-builds"
        (builds / "Windows").mkdir(parents=True)
        (builds / "Windows" / "Game.exe").write_bytes(b"x" * 500)
        wt = self.worktree("tracked")
        (wt / "Binaries" / "keep.dll").write_bytes(b"k")
        git(wt, "add", "-f", "Binaries/keep.dll")
        git(wt, "commit", "-q", "-m", "tracked binary")
        self.assertTrue(builds.exists() and self.run_pass(mode="trim", disposable=["*-builds"])["removed"] == [])
        plan = self.tmp / "p.json"
        for at in (self.later, self.later + 2 * 86400, self.later + 30 * 86400):
            summary = self.run_pass(mode="remove", disposable=["*-builds"], plan_file=str(plan), now=at)
            self.assertTrue((builds / "Windows" / "Game.exe").exists(), "a folder that is not a checkout is never removed")
        self.assertEqual([x["path"] for x in summary["listed"]], [str(builds)])
        self.assertIn("never removed", self.reason(summary, builds))
        self.assertTrue((wt / "Binaries" / "keep.dll").exists())
        self.assertIn("tracked files", self.reason(summary, wt))

    def test_bad_mode_missing_root_and_unreadable_processes_fail_closed(self):
        wt = self.worktree("feature")
        self.assertIn("Unknown", scratch.retain([str(self.root)], mode="purge")["error"])
        self.assertIn("missing", scratch.retain([str(self.tmp / "nope")], lines=[])["kept"][0]["reason"])
        original = scratch.command_lines
        scratch.command_lines = lambda: (_ for _ in ()).throw(RuntimeError("Cannot list running processes"))
        try:
            summary = scratch.retain([str(self.root)], mode="remove", now=self.later)
        finally:
            scratch.command_lines = original
        self.assertIn("Cannot list", summary["error"])
        self.assertTrue((wt / "Intermediate").exists())

    def test_the_folders_of_an_unreadable_program_are_kept_and_the_rest_is_not(self):
        """Also: the same pass never takes unsaved or unpushed work, or a worktree with a junction in it."""
        import collector
        names = ("busy", "idle", "unsaved", "unpushed", "linked")
        made = {n: self.worktree(n, pushed=n != "unpushed") for n in names}
        for wt in made.values():
            scratch._remove_tree(wt / "Saved")      # a scoped pass keeps a worktree with ignored files of its own
        (made["unsaved"] / "Work.cpp").write_text("changed", encoding="utf-8")
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "film.bin").write_bytes(b"x")
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(made["linked"] / "Intermediate" / "out"))
            self.addCleanup(lambda: os.path.lexists(link) and os.rmdir(link))
            link = made["linked"] / "Intermediate" / "out"
        else:
            os.symlink(outside, made["linked"] / "Intermediate" / "out", target_is_directory=True)
        rows = [(1, "me", "me"), (2, "powershell.exe", "", ("agent.exe",))]
        rules = [{"program": "powershell.exe", "under": "agent.exe", "uses": [str(made["busy"] / "Intermediate")]}]
        policy = dict(repository=str(self.host), roots=[str(self.root)], mode="remove")

        def go(at, rules):
            with patch.object(scratch, "command_lines", side_effect=lambda r=(): scratch.readable_lines(rows, 1, r)), \
                    patch.object(collector.time, "time", return_value=at):
                return collector.collect(policy, self.tmp / "state", True, unreadable=rules)
        held = go(self.later, ())                   # nobody has said what it uses: nothing at all changes
        self.assertIn("powershell.exe under agent.exe", held["waiting"])
        self.assertTrue(all((wt / "Binaries").exists() for wt in made.values()))
        first = go(self.later, rules)
        self.assertEqual([Path(p["path"]).name for p in first["planned"]], ["idle"])
        self.assertFalse((made["idle"] / "Intermediate").exists())
        go(self.later + 60 * 86400, rules)          # past the day on the plan
        self.assertFalse(made["idle"].exists())
        go(self.later + 120 * 86400, rules)         # past the quarantine
        for name in ("busy", "unsaved", "linked"):
            self.assertTrue((made[name] / "Binaries" / "Win64" / "big.bin").exists(), name)
        self.assertEqual((made["unsaved"] / "Work.cpp").read_text(encoding="utf-8"), "changed")
        self.assertTrue((made["unpushed"] / "Work.cpp").exists())
        self.assertTrue((outside / "film.bin").exists())
        self.assertEqual(git(self.host, "branch", "--list", "claude/idle").strip(), "claude/idle")

    def test_a_program_that_starts_just_before_the_move_stops_it(self):
        wt = self.worktree("late")
        plan = str(self.tmp / "p.json")
        self.run_pass(mode="remove", plan_file=plan)
        summary = self.run_pass(mode="remove", plan_file=plan, now=self.later + 60 * 86400, view=lambda: [scratch.Uses(wt)])
        self.assertIn("Became busy", self.reason(summary, wt))
        self.assertTrue(wt.exists())

    def test_a_process_list_with_hidden_command_lines_is_not_trusted(self):
        rows = [(10, "pythonw.exe", r"pythonw C:\node\node_worker.py"), (11, "svchost.exe", ""), (4, "System", "")]
        self.assertEqual(scratch.readable_lines(rows, 10), ["pythonw c:/node/node_worker.py"])
        with self.assertRaisesRegex(RuntimeError, "powershell.exe"):   # another account's job: folder unknown
            scratch.readable_lines(rows + [(12, "powershell.exe", "")], 10)
        with self.assertRaisesRegex(RuntimeError, "UnrealEditor-Cmd.exe"):
            scratch.readable_lines(rows + [(13, "UnrealEditor-Cmd.exe", None)], 10)
        with self.assertRaisesRegex(RuntimeError, "own process"):
            scratch.readable_lines(rows, 99)
        with self.assertRaisesRegex(RuntimeError, "own process"):
            scratch.readable_lines([], 10)

    def test_programs_it_cannot_see_into_make_a_pass_that_changes_nothing(self):
        wt = self.worktree("idle")
        original = scratch.command_lines
        scratch.command_lines = lambda: (_ for _ in ()).throw(
            scratch.Blind("Cannot read the command line of 2 running program(s)", ["pythonw c:/node/node_worker.py"], ["cmd.exe", "powershell.exe"]))
        try:
            summary = scratch.retain([str(self.root)], mode="remove", now=self.later)
        finally:
            scratch.command_lines = original
        self.assertEqual(summary["error"], "")
        self.assertIn("cannot see into (cmd.exe, powershell.exe)", summary["waiting"])
        self.assertEqual(summary["freed_bytes"], 0)
        self.assertEqual([q for q in summary["quarantined"] if q.get("to")], [])
        self.assertTrue((wt / "Intermediate").exists())          # nothing trimmed
        self.assertTrue(wt.exists())
        self.assertIsInstance(scratch.Blind("x", [], []), RuntimeError)

    def test_a_job_writing_only_to_the_results_folder_keeps_its_worktree(self):
        wt = self.worktree("audit")
        results = self.root / (wt.name + "-results")
        results.mkdir()
        (results / "d7.log").write_text("try 1", encoding="utf-8")
        os.utime(results / "d7.log", (self.later - 60, self.later - 60))
        summary = scratch.retain([str(self.root)], mode="remove", now=self.later,
                                 lines=[f"powershell -file {results.as_posix().lower()}/driver.ps1"])
        self.assertIn("Used", self.reason(summary, wt))
        self.assertIn(str(wt), summary["named"])
        self.assertEqual(summary["processes"], 1)
        self.assertTrue((wt / "Intermediate").exists())

    def test_node_worker_pass_protects_its_own_folders_and_writes_a_receipt(self):
        import node_worker
        wt = self.worktree("feature")
        work = self.root / "node-work"
        (work / "fletchery" / "Harbor" / "Intermediate").mkdir(parents=True)
        said = []
        original = scratch.command_lines
        scratch.command_lines = lambda: []
        clock = patch("scratch.time.time", return_value=self.later)
        clock.start()
        self.addCleanup(clock.stop)
        try:
            self.assertEqual(node_worker.scratch_pass({"workRoot": str(work)}, said.append), {})
            found = node_worker.scratch_pass({"workRoot": str(work), "scratchRoots": [str(self.root)]}, said.append)
        finally:
            scratch.command_lines = original
        self.assertEqual(found["error"], "")
        self.assertFalse((wt / "Intermediate").exists())
        self.assertTrue((work / "fletchery" / "Harbor" / "Intermediate").exists())
        self.assertTrue((work / "fletchery" / "scratch-retention.json").exists())
        self.assertTrue(any("trimmed 3" in line for line in said))

    def test_node_worker_compacts_its_checkout_and_keeps_live_and_hand_made_markers(self):
        import node_worker
        work = self.tmp / "nodework"
        ws = work / "fletchery" / "Harbor"
        git(self.tmp, "clone", "-q", str(self.remote), str(ws))
        for n in range(3):   # three more packs, as repeated fetches leave them
            (ws / f"f{n}.txt").write_text(str(n), encoding="utf-8")
            git(ws, "add", "-A")
            git(ws, "commit", "-q", "-m", f"c{n}")
            git(ws, "repack", "-q", "-d")
        packs = ws / ".git" / "objects" / "pack"
        names = sorted(p for p in packs.glob("*.pack"))
        self.assertGreaterEqual(len(names), 3)
        stale, live, hand = (names[i].with_suffix(".keep") for i in range(3))
        stale.write_text("fetch-pack 111 on HOST\n", encoding="utf-8")
        live.write_text("fetch-pack 222 on HOST\n", encoding="utf-8")
        hand.write_text("kept by hand\n", encoding="utf-8")
        old_tmp, new_tmp = packs / "tmp_pack_old", packs / "tmp_pack_new"
        old_tmp.write_bytes(b"x" * 10)
        new_tmp.write_bytes(b"x" * 10)
        os.utime(old_tmp, (time.time() - 3 * 86400,) * 2)
        head = git(ws, "rev-parse", "HEAD")
        cfg = {"workRoot": str(work), "compactMinGB": 50}
        self.assertFalse(node_worker.compact_checkout(cfg, lambda _: None)["ran"])      # under the threshold
        cfg["compactMinGB"] = 0.0000001
        (ws / ".git" / "index.lock").write_text("", encoding="utf-8")
        self.assertEqual(node_worker.compact_checkout(cfg, lambda _: None)["why"], "a git lock exists")
        self.assertTrue(stale.exists())
        (ws / ".git" / "index.lock").unlink()
        git(ws, "worktree", "add", "-q", "-b", "session", str(self.tmp / "session-wt"), "HEAD")
        self.assertIn("other worktrees", node_worker.compact_checkout(cfg, lambda _: None)["why"])
        self.assertTrue(stale.exists())
        git(ws, "worktree", "remove", str(self.tmp / "session-wt"))
        said = []
        out = node_worker.compact_checkout(cfg, said.append, alive=lambda pid: pid == 222)
        self.assertTrue(out["ran"], out)
        self.assertEqual((out["keeps"], out["tmp"]), (1, 1))
        self.assertFalse(stale.exists() or old_tmp.exists())
        self.assertTrue(live.exists() and hand.exists())   # gc --prune=now itself clears every tmp_pack_*
        self.assertEqual(git(ws, "rev-parse", "HEAD"), head)
        git(ws, "fsck", "--connectivity-only")
        self.assertLessEqual(len(list(packs.glob("*.pack"))), 3)   # the two kept packs and the one gc wrote
        self.assertIn("1 stale fetch markers", said[0])
        self.assertEqual(node_worker.compact_checkout({"workRoot": str(work), "compactMinGB": 0})["before_bytes"], 0)


if __name__ == "__main__":
    unittest.main()

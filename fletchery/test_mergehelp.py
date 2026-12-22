"""The merge helper (mergehelp.py): backend choice and spend limits, which PR it picks, and a real conflict resolved in
a real git repository with a stand-in for Claude. It never force-pushes and pushes nothing when a conflict is left."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
import mergehelp  # noqa: E402


def cfg(state, **mh):
    # Exercise the API budget path independently of the installed provider and calendar date, with fixing on: the
    # defaults are off (SettingsTests.test_everything_that_writes_to_github_is_off_by_default).
    for k in ("enabled", "fixConflicts", "fixChecks"):
        mh.setdefault(k, True)
    mh.setdefault("backend", "api")
    mh.setdefault("model", "claude-opus-5-5")
    mh.setdefault("budgetUntil", "")
    return SimpleNamespace(state_dir=str(state), repo="o/r", base_branch="Test-Staging", merge_helper=mh)


class FakeGH:
    def __init__(self, prs=(), full=None, checks=None, statuses=None, pushed="2026-01-01T00:00:00Z"):
        self.prs, self.full, self.checks, self.pushed = list(prs), full or {}, checks or {}, pushed
        self.statuses = statuses or {}
        self.posts = []

    def api(self, path, method="GET", body=None, paginate=False, fresh=False):
        if method in ("POST", "PUT"):
            self.posts.append((path, body))
            return {}
        if "/pulls?" in path:
            return self.prs
        if "/check-runs" in path:
            return self.checks.get(path.split("/commits/")[1].split("/")[0], {"check_runs": []})
        if "/status?" in path:
            return {"statuses": self.statuses.get(path.split("/commits/")[1].split("/")[0], [])}
        if "/commits/" in path:
            return {"commit": {"committer": {"date": self.pushed}}}
        if "/pulls/" in path:
            return self.full.get(int(path.rsplit("/", 1)[1]), {})
        return {}


def pr(n, sha="a" * 40, ref="feature", draft=False, labels=()):
    return {"number": n, "title": f"PR {n}", "body": "", "draft": draft, "labels": [{"name": x} for x in labels],
            "head": {"ref": ref, "sha": sha, "repo": {"full_name": "o/r"}}}


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def helper(self, key="sk-ant-test", **mh):
        return mergehelp.MergeHelper(cfg(self.dir, **mh), FakeGH(), lambda *_: None, key_reader=lambda: key)

    def test_page_choices_are_checked_and_kept(self):
        h = self.helper()
        self.assertEqual(h.backend(), "api")
        h.set({"backend": "subscription", "model": "claude-sonnet-5-5", "enabled": 0})
        h2 = self.helper()
        self.assertEqual((h2.backend(), h2.setting("model"), h2.setting("enabled")), ("subscription", "claude-sonnet-5-5", False))
        with self.assertRaises(ValueError):
            h.set({"backend": "cheap"})
        with self.assertRaises(ValueError):
            h.set({"model": "gpt; rm -rf"})

    def test_everything_that_writes_to_github_is_off_by_default(self):
        c = SimpleNamespace(state_dir=str(self.dir), repo="o/r", base_branch="main", merge_helper={})
        gh = FakeGH()
        gh.api = lambda *a, **k: self.fail("asked GitHub while off")
        h = mergehelp.MergeHelper(c, gh, lambda *_: None, key_reader=lambda: "k", repos=lambda: ["o/art"])
        self.assertEqual([h.setting(k) for k in ("enabled", "fixChecks", "fixConflicts", "autoMerge")], [False] * 4)
        self.assertEqual((h.repos(), h.merge_targets(), h.fixing()), (["o/r"], [], False))
        self.assertEqual((h.prof["budgetUsd"], h.prof["budgetFrom"], h.prof["budgetUntil"]), (0.0, "", ""))
        h.tick()
        self.assertIsNone(h._thread)
        c.merge_helper = {"enabled": True}                       # the master switch alone fixes and merges nothing
        h = mergehelp.MergeHelper(c, gh, lambda *_: None, key_reader=lambda: "k")
        h._pass()
        self.assertIn("Fixing is off", h.last_note)

    def test_opencode_is_refused(self):
        h = self.helper()
        with self.assertRaisesRegex(ValueError, "no longer used"):
            h.set({"backend": "opencode"})
        with self.assertRaises(ValueError):
            h.set({"model": "opencode-go/some-model"})
        self.assertNotEqual(self.helper(backend="opencode").why_not(), "")
        for saved in ({"model": "opencode-go/some-model"}, {"backend": "opencode"}):      # chosen before the upgrade
            (self.dir / "merge-helper.json").write_text(json.dumps(saved), encoding="utf-8")
            self.assertNotEqual(self.helper().why_not(), "")
        h = self.helper()
        h._run = lambda *a, **k: self.fail("started a program")
        with self.assertRaises(mergehelp.ProviderUnavailable):
            h.claude("test", self.dir)

    def test_invalid_model_does_not_partially_change_settings(self):
        h = self.helper()
        with self.assertRaises(ValueError):
            h.set({"enabled": False, "backend": "subscription", "model": "opencode-go/some-model"})
        self.assertTrue(h.setting("enabled"))
        self.assertEqual(h.backend(), "api")

    def test_no_total_budget_means_no_total_limit(self):
        h = self.helper()
        h._record({"at": "2020-01-01T00:00:00Z", "backend": "api", "cost_usd": 9999})
        self.assertEqual(h.why_not(), "")

    def test_a_run_gets_a_short_list_of_variables(self):
        base = {"Path": "x", "USERPROFILE": "u", "GH_TOKEN": "a", "GITHUB_TOKEN": "b", "AWS_SECRET_ACCESS_KEY": "c",
                "NODE_OPTIONS": "d", "GIT_CONFIG_GLOBAL": "e", "SOMETHING": "f", "CLAUDE_CODE_OAUTH_TOKEN": "g"}
        own = {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "CLAUDE_CODE_DISABLE_AUTO_MEMORY", "Path", "USERPROFILE"}
        self.assertEqual(set(mergehelp.claude_env("api", "k", base)), own | {"ANTHROPIC_API_KEY", "CLAUDE_CODE_PROMPT_CACHE_TTL"})
        self.assertEqual(set(mergehelp.claude_env("subscription", "", base)), own | {"CLAUDE_CODE_OAUTH_TOKEN"})

    def test_protected_paths(self):
        for x in (".github/workflows/a.yml", "sub/.claude/settings.json", ".opencode/x", "CLAUDE.md", "a/AGENTS.md", ".mcp.json",
                  "opencode.json", ".gitattributes", ".GitHub\\workflows\\a.yml", ".github./a", ".husky/pre-commit"):
            self.assertTrue(mergehelp.protected(x), x)
        for x in ("src/a.py", "docs/github.md", "claude/readme.md", "a.gitignore"):
            self.assertFalse(mergehelp.protected(x), x)

    def test_decisions_name_conflicted_files_only(self):
        said = "TAKE BASE: a.bin\n- KEEP PR: `b.png`\nTAKE BASE: ../elsewhere\nTAKE BASE: other.txt"
        self.assertEqual(mergehelp.decisions(said, ["a.bin", "b.png"]), {"a.bin": "theirs", "b.png": "ours"})

    def test_after_the_credit_expires_it_uses_the_subscription(self):
        h = self.helper(budgetUntil=(date.today() - timedelta(days=1)).isoformat())
        self.assertEqual(h.backend(), "subscription")
        self.assertEqual(self.helper(budgetUntil=(date.today() + timedelta(days=3)).isoformat()).backend(), "api")

    def test_api_waits_for_a_key_and_stops_at_the_limits(self):
        self.assertIn("API key", self.helper(key="").why_not())
        h = self.helper(dailyUsd=5, budgetUsd=8, budgetFrom="2000-01-01")
        self.assertEqual(h.why_not(), "")
        h._record({"at": mergehelp.now_iso(), "backend": "api", "cost_usd": 5.5})
        self.assertIn("Today's API limit", h.why_not())
        h._record({"at": "2020-01-01T00:00:00Z", "backend": "api", "cost_usd": 3})
        self.assertIn("used up", h.why_not())
        s = h.spend()
        self.assertEqual((s["api_total_usd"], s["api_today_usd"], s["budget_left_usd"]), (8.5, 5.5, 0.0))
        h.set({"backend": "subscription"})
        self.assertEqual(h.why_not(), "")

    def test_the_key_reaches_only_the_api_backend(self):
        base = {"PATH": "x", "ANTHROPIC_API_KEY": "old", "FLETCHERY_ANTHROPIC_API_KEY": "k", "ANTHROPIC_AUTH_TOKEN": "t"}
        sub = mergehelp.claude_env("subscription", "", base)
        self.assertNotIn("ANTHROPIC_API_KEY", sub)
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", sub)
        self.assertNotIn("FLETCHERY_ANTHROPIC_API_KEY", sub)
        self.assertEqual(mergehelp.claude_env("api", "sk-ant-new", base)["ANTHROPIC_API_KEY"], "sk-ant-new")

    def test_cache_ttl_is_pinned_on_the_api_only(self):
        base = {"PATH": "x", "CLAUDE_CODE_PROMPT_CACHE_TTL": "1h"}
        self.assertEqual(mergehelp.claude_env("api", "k", base)["CLAUDE_CODE_PROMPT_CACHE_TTL"], "5m")
        self.assertEqual(mergehelp.claude_env("api", "k", base, cache_ttl="1h")["CLAUDE_CODE_PROMPT_CACHE_TTL"], "1h")
        self.assertEqual(mergehelp.claude_env("api", "k", base, cache_ttl="9d")["CLAUDE_CODE_PROMPT_CACHE_TTL"], "5m")
        self.assertEqual(mergehelp.claude_env("subscription", "", base)["CLAUDE_CODE_PROMPT_CACHE_TTL"], "1h")
        self.assertEqual(mergehelp.claude_env("api", "k", base)["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")

    def test_view_never_carries_the_key(self):
        v = json.dumps(self.helper(key="sk-ant-secret-value").view())
        self.assertNotIn("secret", v)
        self.assertIn('"key_set": true', v)


class PickTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_conflicts_first_then_failed_quick_checks_once_per_head(self):
        gh = FakeGH(prs=[pr(1, "1" * 40, "a"), pr(2, "2" * 40, "b"), pr(3, "3" * 40, "c", draft=True), pr(4, "4" * 40, "d", labels=["no-claude"])],
                    full={1: {"mergeable_state": "unstable"}, 2: {"mergeable_state": "dirty"}, 3: {"mergeable_state": "dirty"}, 4: {"mergeable_state": "dirty"}},
                    checks={"1" * 40: {"check_runs": [
                        {"name": "PR check / Cheap checks", "status": "completed", "conclusion": "failure", "started_at": "2", "id": 9},
                        {"name": "PR check / Compile and test", "status": "completed", "conclusion": "failure", "started_at": "2", "id": 8}]}})
        h = mergehelp.MergeHelper(cfg(self.dir), gh, lambda *_: None, key_reader=lambda: "k")
        job = h.next_job()
        self.assertEqual((job["number"], job["kind"]), (2, "conflict"))
        h.tried["2:" + "2" * 40 + ":conflict"] = "x"
        job = h.next_job()
        self.assertEqual((job["number"], job["kind"], job["check"]["id"]), (1, "fix", 9))
        h.tried["1:" + "1" * 40 + ":fix"] = "x"
        self.assertIsNone(h.next_job())

    def test_tried_conflict_does_not_become_a_check_repair(self):
        gh = FakeGH(prs=[pr(1)], full={1: {"mergeable_state": "dirty"}})
        h = mergehelp.MergeHelper(cfg(self.dir, autoMerge=False), gh, lambda *_: None, key_reader=lambda: "k")
        h.tried["1:" + "a" * 40 + ":conflict"] = "x"
        h._pushed_min = lambda *args: self.fail("already tried, should not fetch commit")
        h._pass()
        self.assertIn("already attempted", h.last_note)
        self.assertFalse(h.error)
        gh.api = lambda *a, **kw: 1 / 0
        h._pass()
        self.assertIn("Could not finish", h.error)

    def test_any_failed_check_is_taken_unless_limited_to_named_ones(self):
        checks = {"5" * 40: {"check_runs": [
            {"name": "PR check / Cheap checks", "status": "completed", "conclusion": "success", "started_at": "2", "id": 1},
            {"name": "PR check / Tip status", "status": "completed", "conclusion": "skipped", "started_at": "2", "id": 2},
            {"name": "PR check / Compile and test", "status": "completed", "conclusion": "failure", "started_at": "1", "id": 3},
            {"name": "PR check / Compile and test", "status": "completed", "conclusion": "success", "started_at": "0", "id": 4}]}}
        gh = FakeGH(prs=[pr(5, "5" * 40, "e")], full={5: {"mergeable_state": "blocked"}}, checks=checks)
        job = mergehelp.MergeHelper(cfg(self.dir), gh, lambda *_: None, key_reader=lambda: "k").next_job()
        self.assertEqual((job["kind"], job["check"]["id"], job["check"]["name"]), ("fix", 3, "PR check / Compile and test"))
        named = mergehelp.MergeHelper(cfg(self.dir, fixAllChecks=False), gh, lambda *_: None, key_reader=lambda: "k")
        self.assertIsNone(named.next_job())

    def test_a_check_running_again_is_not_taken(self):
        checks = {"6" * 40: {"check_runs": [
            {"name": "PR check / Compile and test", "status": "completed", "conclusion": "failure", "started_at": "1", "id": 3},
            {"name": "PR check / Compile and test", "status": "in_progress", "conclusion": None, "started_at": "2", "id": 4}]}}
        gh = FakeGH(prs=[pr(6, "6" * 40, "f")], full={6: {"mergeable_state": "blocked"}}, checks=checks)
        self.assertIsNone(mergehelp.MergeHelper(cfg(self.dir), gh, lambda *_: None, key_reader=lambda: "k").next_job())

    def test_a_failed_commit_status_is_taken_when_there_are_no_check_runs(self):
        sha = "7" * 40
        gh = FakeGH(prs=[pr(7, sha, "g")], full={7: {"mergeable_state": "blocked"}},
                    checks={sha: {"check_runs": []}},
                    statuses={sha: [
                        {"context": "PR check / Cheap checks", "state": "success", "id": 11},
                        {"context": "PR check / Compile and test", "state": "failure", "id": 12,
                         "target_url": "https://example.org/check", "created_at": "2026-11-26T07:41:12Z"}]})
        job = mergehelp.MergeHelper(cfg(self.dir), gh, lambda *_: None, key_reader=lambda: "k").next_job()
        self.assertEqual((job["kind"], job["check"]["name"], job["check"]["id"]),
                         ("fix", "PR check / Compile and test", 12))
        self.assertEqual(job["check"]["url"], "https://example.org/check")

    def test_a_pending_status_or_a_newer_success_is_not_a_failure(self):
        sha = "8" * 40
        old = {"context": "PR check / Compile and test", "state": "failure", "id": 21, "created_at": "1"}
        gh = FakeGH(prs=[pr(8, sha, "h")], full={8: {"mergeable_state": "blocked"}},
                    statuses={sha: [old, dict(old, state="pending", id=22, created_at="2")]})
        self.assertIsNone(mergehelp.MergeHelper(cfg(self.dir), gh, lambda *_: None, key_reader=lambda: "k").next_job())
        newer = FakeGH(prs=[pr(8, sha, "h")], full={8: {"mergeable_state": "blocked"}},
                       checks={sha: {"check_runs": [
                           {"name": "PR check / Compile and test", "status": "completed", "conclusion": "success",
                            "started_at": "3", "id": 23}]}},
                       statuses={sha: [old]})
        self.assertIsNone(mergehelp.MergeHelper(cfg(self.dir), newer, lambda *_: None, key_reader=lambda: "k").next_job())

    def test_the_log_excerpt_keeps_the_failed_lines_far_above_the_end(self):
        log = "\n".join(["start"] + ["noise %d" % i for i in range(2000)] + ["Error: library -> pharmacy: 6 lane samples on the asphalt"]
                        + ["cleanup %d" % i for i in range(600)])
        out = mergehelp.log_excerpt(log)
        self.assertIn("library -> pharmacy", out)
        self.assertTrue(out.endswith("cleanup 599"))
        self.assertNotIn("noise 5\n", out)

    def test_bots_forks_and_unwanted_fixes_are_left_alone(self):
        def job(p, **mh):
            gh = FakeGH(prs=[p], full={2: {"mergeable_state": "dirty"}})
            return mergehelp.MergeHelper(cfg(self.dir, **mh), gh, lambda *_: None, key_reader=lambda: "k").next_job()
        self.assertIsNotNone(job(pr(2)))
        fork = pr(2)
        fork["head"]["repo"]["full_name"] = "else/r"
        for p in (dict(pr(2), user={"type": "Bot", "login": "x"}), dict(pr(2), user={"type": "User", "login": "x[bot]"}), fork):
            self.assertIsNone(job(p))
        self.assertIsNone(job(pr(2), fixConflicts=False))
        self.assertIsNone(job(pr(2), projects={"o/r": {"fixConflicts": False}}))
        self.assertIsNone(job(pr(2), fixConflicts=False, projects={"o/r": {"fixConflicts": True}}))   # a project cannot turn it on

    def test_a_branch_pushed_minutes_ago_is_left_alone(self):
        gh = FakeGH(prs=[pr(2)], full={2: {"mergeable_state": "dirty"}}, pushed=mergehelp.now_iso())
        self.assertIsNone(mergehelp.MergeHelper(cfg(self.dir), gh, lambda *_: None, key_reader=lambda: "k").next_job())


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class ConflictTests(unittest.TestCase):
    """A real repository: origin (bare), a base branch and a PR branch that both changed the same line."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        d = Path(self.tmp.name)
        self.origin = d / "origin.git"
        git(d, "init", "--bare", "-b", "Test-Staging", str(self.origin))
        seed = d / "seed"
        git(d, "clone", str(self.origin), str(seed))
        (seed / "a.txt").write_text("one\n")
        git(seed, "add", "."); git(seed, "commit", "-m", "base"); git(seed, "push", "origin", "HEAD:Test-Staging")
        git(seed, "checkout", "-b", "feature")
        (seed / "a.txt").write_text("one from the PR\n")
        git(seed, "commit", "-am", "pr"); git(seed, "push", "origin", "feature")
        self.sha = git(seed, "rev-parse", "HEAD")
        git(seed, "checkout", "Test-Staging")
        (seed / "a.txt").write_text("one from the base\n")
        git(seed, "commit", "-am", "base change"); git(seed, "push", "origin", "Test-Staging")
        self.state = d / "state"
        work = self.state / "merge-helper"
        work.mkdir(parents=True)
        git(work, "clone", "--no-checkout", str(self.origin), str(work / "repo"))
        self.gh = FakeGH()

    def tearDown(self):
        self.tmp.cleanup()

    @unittest.skipUnless(os.name == "nt", "junctions are a Windows thing")
    def test_dropping_a_worktree_leaves_what_a_junction_points_to(self):
        repo, wt = self.state / "merge-helper" / "repo", self.state / "merge-helper" / "pr-9"
        git(repo, "worktree", "add", "--detach", str(wt), "origin/Test-Staging")
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep\n")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(wt / "link"), str(outside)], check=True, capture_output=True)
        (wt / "read-only.txt").write_text("x\n")
        os.chmod(wt / "read-only.txt", 0o444)
        h = mergehelp.MergeHelper(cfg(self.state), self.gh, lambda *_: None, key_reader=lambda: "k")
        h._drop_worktree(repo, wt)
        self.assertFalse(wt.exists())
        self.assertTrue((outside / "keep.txt").exists())
        self.assertNotIn("pr-9", git(repo, "worktree", "list"))

    def helper(self, resolve, act=None, says="Kept both."):
        """`act(folder)`: what the stand-in for Claude does instead of resolving a.txt; `says`: its answer."""
        real = subprocess.run
        calls = []

        def run(cmd, **kw):
            if cmd[0] == "claude":
                calls.append(cmd)
                self.env = kw["env"]
                if act:
                    act(Path(kw["cwd"]))
                elif resolve:
                    Path(kw["cwd"], "a.txt").write_text("one from the base and the PR\n")
                out = {"total_cost_usd": 0.42, "num_turns": 3, "is_error": False, "result": says, "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 120, "cache_creation": {"ephemeral_5m_input_tokens": 120, "ephemeral_1h_input_tokens": 0}}}
                return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")
            return real(cmd, **kw)
        h = mergehelp.MergeHelper(cfg(self.state), self.gh, lambda *_: None, run=run, key_reader=lambda: "sk-ant-k")
        h.calls = calls
        return h

    def job(self):
        return {"number": 7, "title": "t", "body": "", "head": "feature", "sha": self.sha, "kind": "conflict"}

    def test_resolved_merge_is_pushed_to_the_pr_branch(self):
        h = self.helper(resolve=True)
        self.assertEqual(h.do(self.job()), "pushed")
        tip = git(self.origin, "rev-parse", "feature")
        self.assertNotEqual(tip, self.sha)
        self.assertEqual(git(self.origin, "show", f"{tip}:a.txt"), "one from the base and the PR")
        self.assertEqual(len(git(self.origin, "rev-list", "--parents", "-n1", tip).split()), 3)   # a merge, not a rewrite
        cmd = h.calls[0]
        self.assertIn("--max-budget-usd", cmd)
        self.assertIn("claude-opus-5-5", cmd)
        for flag in mergehelp.CLAUDE_CACHE_FLAGS:
            self.assertIn(flag, cmd)
        run = h.runs()[-1]
        self.assertEqual((run["result"], run["cost_usd"], run["backend"]), ("pushed", 0.42, "api"))
        self.assertEqual((run["cache_read_tokens"], run["cache_write_tokens"], run["cache_write_1h_tokens"]), (900, 120, 0))
        self.assertIn("resolved the conflicts", self.gh.posts[0][1]["body"])
        self.assertFalse((self.state / "merge-helper" / "pr-7").exists())

    def test_quota_failure_pauses_repairs_without_burning_the_head_or_commenting(self):
        h = self.helper(resolve=True)
        fake = h._run
        def quota(cmd, **kw):
            if cmd[0] == "claude":
                return subprocess.CompletedProcess(cmd, 1, json.dumps({"is_error": True, "subtype": "success",
                    "result": "You have hit your weekly limit", "num_turns": 1}), "")
            return fake(cmd, **kw)
        h._run = quota
        self.assertEqual(h.do(self.job()), "paused")
        self.assertEqual(self.gh.posts, [])
        again = self.helper(resolve=True)
        self.assertTrue(again.may_try(f"7:{self.sha}:conflict"))
        self.assertIn("quota", again.why_not())
        again.set({"backend": "subscription"})
        self.assertEqual(again.why_not(), "")

    def test_a_conflict_left_pushes_nothing(self):
        h = self.helper(resolve=False)
        self.assertEqual(h.do(self.job()), "gave up")
        self.assertEqual(git(self.origin, "rev-parse", "feature"), self.sha)
        self.assertIn("needs a person", self.gh.posts[0][1]["body"])

    def seed_branch(self, files, branch="feature"):
        """Commit `files` on a branch of origin; returns the new tip."""
        seed = self.origin.parent / "seed"
        git(seed, "checkout", branch)
        for name, text in files.items():
            (seed / name).parent.mkdir(parents=True, exist_ok=True)
            (seed / name).write_text(text, newline="\n")
        git(seed, "add", "-A"); git(seed, "commit", "-m", "more"); git(seed, "push", "origin", branch)
        return git(seed, "rev-parse", "HEAD")

    def refused(self, h, why, job=None):
        job = job or self.job()
        self.assertEqual(h.do(job), "gave up")
        self.assertEqual(git(self.origin, "rev-parse", "feature"), job["sha"])         # nothing pushed
        self.assertIn(why, h.runs()[-1]["detail"])

    def fix_job(self):
        return {**self.job(), "kind": "fix", "check": {"name": "Cheap `checks` @x", "id": 5, "url": ""}}

    def test_the_run_has_file_tools_only_in_the_worktree(self):
        h = self.helper(resolve=True)
        h.do(self.job())
        cmd = h.calls[0]
        for flag in ("--restricted", "--safe-mode", "--strict-mcp-config", "--disable-slash-commands"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "dontAsk")
        for flag in ("--tools", "--allowedTools"):
            self.assertEqual(cmd[cmd.index(flag) + 1], "Read,Edit,Write,Glob,Grep")
        self.assertNotIn("--add-dir", cmd)
        self.assertFalse(any("python" in x.lower() for x in cmd))
        self.assertLessEqual({k.upper() for k in self.env}, mergehelp.ENV_KEEP | {
            "ANTHROPIC_API_KEY", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "CLAUDE_CODE_DISABLE_AUTO_MEMORY"})

    def test_what_claude_says_is_not_posted(self):
        h = self.helper(resolve=True, says="Look at C:/Users/someone/secret.txt")
        self.assertEqual(h.do(self.job()), "pushed")
        body = self.gh.posts[0][1]["body"]
        self.assertNotIn("someone", body)
        self.assertNotIn("$", body)
        self.assertIn("1 conflicted file(s) resolved", body)
        self.assertNotIn("someone", git(self.origin, "log", "-1", "--format=%B", "feature"))

    def test_an_error_on_the_pc_is_not_posted_either(self):
        h = self.helper(resolve=True)
        h.prof["maxErrors"] = 1

        def broken(*_):
            raise OSError("C:/Users/someone/x is locked")
        h.clone = broken
        self.assertEqual(h.do(self.job()), "gave up")
        self.assertNotIn("someone", self.gh.posts[0][1]["body"])

    def test_a_resolution_that_changes_a_workflow_or_agent_settings_is_refused(self):
        for name in (".github/workflows/new.yml", ".claude/settings.json", "sub/.opencode/x.json", "CLAUDE.md"):
            def act(d):
                (d / "a.txt").write_text("both\n")
                (d / name).parent.mkdir(parents=True, exist_ok=True)
                (d / name).write_text("x")
            with self.subTest(name):
                self.refused(self.helper(True, act), "not allowed")

    def test_a_conflict_in_a_workflow_is_left_to_a_person(self):
        self.seed_branch({".github/workflows/a.yml": "base\n"}, "Test-Staging")
        sha = self.seed_branch({".github/workflows/a.yml": "pr\n"})
        h = self.helper(resolve=True)
        self.refused(h, "left to a person", {**self.job(), "sha": sha})
        self.assertEqual(h.calls, [])

    def test_a_fix_that_changes_a_workflow_or_agent_settings_is_refused(self):
        for name in (".github/workflows/new.yml", ".claude/settings.json", ".opencode/x.json"):
            def act(d):
                (d / name).parent.mkdir(parents=True, exist_ok=True)
                (d / name).write_text("x")
            with self.subTest(name):
                self.refused(self.helper(True, act), "not allowed", self.fix_job())

    def test_a_fix_is_committed_under_fixed_words(self):
        h = self.helper(True, lambda d: (d / "b.txt").write_text("new\n"), says="private words")
        self.assertEqual(h.do(self.fix_job()), "pushed")
        self.assertEqual(git(self.origin, "log", "-1", "--format=%B", "feature"), "Fix Cheap checks x (Fletchery merge helper)")
        self.assertNotIn("private words", self.gh.posts[0][1]["body"])

    def test_a_changed_git_link_stops_the_run(self):
        def act(d):
            (d / "a.txt").write_text("both\n")
            (d / ".git").write_text("gitdir: elsewhere\n")
        self.assertEqual(self.helper(True, act).do(self.job()), "error")
        self.assertEqual(git(self.origin, "rev-parse", "feature"), self.sha)

    def test_hooks_never_run(self):
        ran = self.state / "hook-ran"
        hook = f"#!/bin/sh\necho x >> '{ran.as_posix()}'\n"
        names = ("post-checkout", "pre-commit", "post-commit", "pre-merge-commit", "commit-msg", "pre-push", "post-merge")
        sha = self.seed_branch({f".husky/{n}": hook for n in names})
        repo = self.state / "merge-helper" / "repo"
        for n in names:                                          # in the clone's own hooks folder and in the branch
            (repo / ".git" / "hooks" / n).write_text(hook, newline="\n")
            os.chmod(repo / ".git" / "hooks" / n, 0o755)
        unguarded = repo.parent / "unguarded"                    # plain git does run them: the test means something
        git(repo, "fetch", "-q", "origin", "feature")
        git(repo, "worktree", "add", "-q", "--detach", str(unguarded), sha)
        self.assertTrue(ran.exists())
        ran.unlink()
        git(repo, "config", "core.hooksPath", ".husky")
        for n in names:
            os.chmod(unguarded / ".husky" / n, 0o755)
        git(unguarded, "commit", "--allow-empty", "-m", "x")
        self.assertTrue(ran.exists())
        ran.unlink()
        self.assertEqual(self.helper(resolve=True).do({**self.job(), "sha": sha}), "pushed")
        self.assertFalse(ran.exists())

    def test_a_file_without_clear_merge_is_settled_by_a_line(self):
        for says, want in (("TAKE BASE: a.txt", "one from the base"), ("KEEP PR: a.txt", "one from the PR")):
            with self.subTest(says):
                git(self.origin, "update-ref", "refs/heads/feature", self.sha)
                self.assertEqual(self.helper(False, says=says).do(self.job()), "pushed")
                self.assertEqual(git(self.origin, "show", "feature:a.txt"), want)

    def test_a_side_that_deleted_the_file_can_be_taken(self):
        seed = self.origin.parent / "seed"
        git(seed, "checkout", "Test-Staging"); git(seed, "rm", "-q", "a.txt"); git(seed, "commit", "-m", "gone")
        git(seed, "push", "origin", "Test-Staging")
        self.refused(self.helper(False), "still conflicted")
        self.assertEqual(self.helper(False, says="TAKE BASE: a.txt").do(self.job()), "pushed")
        self.assertEqual(git(self.origin, "ls-tree", "--name-only", "feature"), "")

    def test_a_try_the_pc_broke_is_tried_again_later_and_told_only_at_the_last(self):
        h = self.helper(resolve=True)
        key = f"7:{self.sha}:conflict"

        def broken(*_):
            raise OSError("the clone could not be fetched")
        real_clone, h.clone = h.clone, broken
        self.assertEqual(h.do(self.job()), "error")
        self.assertEqual(self.gh.posts, [])                       # one bad moment is not told on the PR
        self.assertFalse(h.may_try(key))                          # not straight away...
        h.errors[key]["at"] = "2000-01-01T00:00:00Z"
        self.assertTrue(h.may_try(key))                           # ...but after retryMinutes
        saved = json.loads((self.state / "merge-helper.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["_errors"][key]["n"], 1)           # and a restart keeps the count
        again = mergehelp.MergeHelper(cfg(self.state), self.gh, lambda *_: None, key_reader=lambda: "k")
        self.assertEqual(again.errors[key]["n"], 1)
        h.clone = real_clone
        self.assertEqual(h.do(self.job()), "pushed")              # the retry lands
        self.assertNotIn(key, h.errors)
        self.assertFalse(h.may_try(key))

    def test_a_try_that_keeps_breaking_is_told_once_and_left(self):
        h = self.helper(resolve=True)
        key = f"7:{self.sha}:conflict"

        def broken(*_):
            raise OSError("disk full")
        h.clone = broken
        for _ in range(2):
            self.assertEqual(h.do(self.job()), "error")
            h.errors[key]["at"] = "2000-01-01T00:00:00Z"
        self.assertEqual(h.do(self.job()), "gave up")
        self.assertEqual(len(self.gh.posts), 1)
        self.assertIn("broke 3 times", self.gh.posts[0][1]["body"])
        h.errors[key]["at"] = "2000-01-01T00:00:00Z"
        self.assertFalse(h.may_try(key))



class UnionMergeTest(unittest.TestCase):
    def table(self, keys, end):
        return b"".join(b"%s,Text %s,note" % (k.encode(), k.encode()) + end for k in ["Key"] + keys)

    def test_doubled_file_is_seen_and_rebuilt(self):
        old = [f"K{i}" for i in range(400)]
        base = self.table(old, b"\r\n")
        theirs = self.table(old + ["Tip.A", "Tip.B"], b"\r\n")
        mine = self.table(old + ["Mine.A"], b"\n")            # this branch rewrote the file with LF endings
        merged = theirs + mine                                # what merge=union made of it
        self.assertTrue(mergehelp.union_doubled(merged, mine, theirs))
        out = mergehelp.union_rebuild(base, mine, theirs)
        self.assertEqual(out, theirs + b"Mine.A,Text Mine.A,note\r\n")
        self.assertFalse(mergehelp.union_doubled(out, mine, theirs))

    def test_a_proper_union_merge_is_left_alone(self):
        old = [f"K{i}" for i in range(400)]
        theirs = self.table(old + ["Tip.A"], b"\r\n")
        mine = self.table(old + ["Mine.A"], b"\r\n")
        merged = self.table(old + ["Tip.A", "Mine.A"], b"\r\n")
        self.assertFalse(mergehelp.union_doubled(merged, mine, theirs))

    def test_rebuild_keeps_the_tips_bytes_and_adds_a_final_line_ending(self):
        theirs = b"a\r\nb\nc"
        out = mergehelp.union_rebuild(b"a\r\n", b"a\nx\nx\n\n", theirs)
        self.assertEqual(out, b"a\r\nb\nc\r\nx\r\n")


    def test_real_git_union_merge_is_repaired_before_the_push(self):
        import shutil
        import subprocess
        import tempfile
        if not shutil.which("git"):
            self.skipTest("no git")
        with tempfile.TemporaryDirectory() as d:
            wt = Path(d)

            def git(*a):
                return subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=d,
                                      capture_output=True, text=True, check=True)
            old = [f"K{i}" for i in range(300)]
            git("init", "-q", "-b", "tip")
            git("config", "user.name", "t"); git("config", "user.email", "t@t")      # as _worktree sets it
            (wt / ".gitattributes").write_bytes(b"*.csv -text merge=union\n")
            (wt / "s.csv").write_bytes(self.table(old, b"\r\n"))
            git("add", "-A"); git("commit", "-q", "-m", "base")
            git("checkout", "-q", "-b", "pr")
            (wt / "s.csv").write_bytes(self.table(old + ["Mine.A"], b"\n"))
            git("commit", "-q", "-am", "mine, with LF endings")
            git("checkout", "-q", "tip")
            (wt / "s.csv").write_bytes(self.table(old + ["Tip.A"], b"\r\n"))
            git("commit", "-q", "-am", "tip")
            git("checkout", "-q", "pr")
            git("merge", "-q", "--no-edit", "--no-ff", "tip")
            self.assertGreater((wt / "s.csv").read_bytes().count(b"K7,"), 1)      # the union merge doubled it
            helper = object.__new__(mergehelp.MergeHelper)
            helper._run, lines = subprocess.run, []
            helper.log = lines.append
            self.assertEqual(helper._repair_union(wt), ["s.csv"])
            self.assertEqual((wt / "s.csv").read_bytes(), self.table(old + ["Tip.A"], b"\r\n") + b"Mine.A,Text Mine.A,note\r\n")
            self.assertEqual(git("status", "--porcelain").stdout.strip(), "")
            self.assertEqual(len(git("rev-list", "--parents", "-1", "HEAD").stdout.split()), 3)   # still the merge commit
            self.assertEqual(helper._repair_union(wt), [])


A, B = "a" * 40, "b" * 40
OK = {"name": "Build", "status": "completed", "conclusion": "success"}


def person(repo, n, sha=A, base="main", state="clean", **over):
    """One pull request as GitHub gives it, on its own and in a list."""
    out = {"number": n, "title": f"PR {n}", "body": "", "state": "open", "draft": False, "labels": [], "mergeable_state": state,
           "user": {"login": "dev", "type": "User"}, "base": {"ref": base},
           "head": {"ref": "feature", "sha": sha, "repo": {"full_name": repo}}}
    out.update(over)
    return out


class MultiGH:
    """GitHub for several repositories: {"o/x": {"info", "prs": [...], "runs": {sha: [...]}, "statuses": {sha: [...]}}}.
    `broken`: parts of a path that answer 502."""

    def __init__(self, repos, pushed="2026-01-01T00:00:00Z", broken=()):
        self.repos, self.pushed, self.broken = repos, pushed, list(broken)
        self.posts, self.gets, self.counts = [], [], True

    def api(self, path, method="GET", body=None, paginate=False, fresh=False):
        if method in ("POST", "PUT"):
            self.posts.append((path, body))
            return {}
        self.gets.append(path)
        parts = path.split("/")
        repo = "/".join(parts[1:3])
        if any(x in path for x in self.broken):
            raise RuntimeError(f"gh api GET {path}: HTTP 502")
        r = self.repos.get(repo) or {}
        if len(parts) == 3:
            return r.get("info", {"default_branch": "main"})
        if "/pulls?" in path:
            base = path.split("base=")[1].split("&")[0]
            return [p for p in r.get("prs") or [] if p["base"]["ref"] == base]
        for what, field, have in (("/check-runs?", "check_runs", "runs"), ("/status?", "statuses", "statuses")):
            if what in path:
                rows = (r.get(have) or {}).get(parts[4], [OK] if have == "runs" and have not in r else [])
                page = int(path.split("&page=")[1]) if "&page=" in path else 1
                out = {field: rows[(page - 1) * 100:page * 100]}
                return {**out, "total_count": len(rows)} if self.counts else out
        if "/commits/" in path:
            return {"commit": {"committer": {"date": self.pushed}}}
        if "/pulls/" in path:
            return next((p for p in r.get("prs") or [] if p["number"] == int(parts[-1])), {})
        return {}


class MergeTests(unittest.TestCase):
    """Only repositories and branches the profile lists, only PRs whose every check passed."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)
        self.lines = []

    def tearDown(self):
        self.tmp.cleanup()

    def helper(self, gh, targets=({"repo": "o/r"},), **mh):
        mh.setdefault("autoMerge", True)
        mh.setdefault("mergeRepos", list(targets))
        return mergehelp.MergeHelper(cfg(self.dir, **mh), gh, self.lines.append, key_reader=lambda: "k",
                                     repos=lambda: ["o/r", "o/art"])

    def one(self, **over):
        """One PR into o/r's default branch."""
        return MultiGH({"o/r": {"prs": [person("o/r", 1, **over)]}})

    def held(self, gh, why="", **mh):
        h = self.helper(gh, **mh)
        self.assertEqual(h.merge_green(), [])
        self.assertEqual(gh.posts, [])
        self.assertIn(why, " ".join([*self.lines, h.merge_error]))
        return h

    PUT = ("repos/o/r/pulls/1/merge", {"merge_method": "merge", "sha": A})

    def test_a_listed_repositorys_green_pr_is_merged_at_the_commit_that_was_checked(self):
        gh = self.one()
        h = self.helper(gh)
        self.assertEqual(h.merge_green(), [(1, "merged (every check passed)")])
        self.assertEqual(gh.posts, [self.PUT])                   # one call, naming the commit; no auto-merge switched on
        h.merge_green()
        self.assertEqual(len(gh.posts), 1)

    def test_two_repositories_merge_into_different_branches(self):
        gh = MultiGH({
            "o/r": {"prs": [person("o/r", 1, base="Test-Staging"), person("o/r", 2)]},
            "o/art": {"info": {"default_branch": "trunk"},
                      "prs": [person("o/art", 3, base="trunk"), person("o/art", 4, base="Test-Staging"), person("o/art", 5, base="develop")]},
            "o/site": {"prs": [person("o/site", 6, base="develop"), person("o/site", 7)]}})
        h = self.helper(gh, [{"repo": "o/r"}, {"repo": "o/art"}, {"repo": "o/site", "base": "develop"}])
        h.merge_green()
        # The profile's baseBranch is Test-Staging; without a `base` its repository still merges into its own default.
        self.assertEqual([x[0] for x in gh.posts],
                         ["repos/o/r/pulls/2/merge", "repos/o/art/pulls/3/merge", "repos/o/site/pulls/6/merge"])
        self.assertTrue(h.merges("O/Art", "trunk"))
        for repo, base in (("o/art", "main"), ("o/art", "Test-Staging"), ("o/site", "main"), ("o/r", "Test-Staging"), ("o/r", "")):
            self.assertFalse(h.merges(repo, base), (repo, base))
        rows = {(r["repo"], r["base"]): r["auto_merge"] for r in h.covered()}
        self.assertEqual(rows, {("o/r", "Test-Staging"): False, ("o/r", "main"): True, ("o/art", "trunk"): True,
                                ("o/site", "develop"): True})

    def test_one_repository_can_have_two_branches(self):
        gh = MultiGH({"o/r": {"prs": [person("o/r", 1), person("o/r", 2, base="next"), person("o/r", 3, base="old")]}})
        self.helper(gh, ["o/r", {"repo": "o/r", "base": "next"}]).merge_green()
        self.assertEqual([x[0] for x in gh.posts], ["repos/o/r/pulls/1/merge", "repos/o/r/pulls/2/merge"])

    def test_the_fixing_base_and_list_do_not_decide_merging(self):
        gh = MultiGH({"o/r": {"prs": [person("o/r", 1, base="Test-Staging")]}, "o/art": {"prs": [person("o/art", 2)]}})
        h = self.held(gh, base="Test-Staging", repos=["o/r", "o/art"], projects={"o/r": {"base": "Test-Staging"}})
        self.assertEqual(h.repos(), ["o/r", "o/art"])
        h = self.helper(gh, [{"repo": "o/art"}], repos="own", fixConflicts=False, fixChecks=False)      # merging alone
        h._pass()
        self.assertEqual([x[0] for x in gh.posts], ["repos/o/art/pulls/2/merge"])
        self.assertEqual((h.repos(), h.fixing()), (["o/r"], False))

    def test_a_list_that_names_nothing_merges_nothing(self):
        for want in ([], None, "watched", "own", "o/r", {"repo": "o/r"}, ["watched"], ["*"], ["o/*"], ["*/r"], ["r"], [{}], [None], [1],
                     [{"repo": "*"}], [{"base": "main"}], [{"repo": "o/r", "branch": "main"}], [{"repo": "o/r", "base": "*"}],
                     [{"repo": "o/r", "base": ""}], [{"repo": "o/r", "base": None}], [{"repo": "o/r", "base": "a b"}],
                     [{"repo": "o/r", "base": ["main"]}]):
            with self.subTest(want):
                self.lines.clear()
                gh = self.one()
                h = self.held(gh, "mergeRepos", mergeRepos=want)
                self.assertEqual(gh.gets, [])
                self.assertIn("mergeRepos", h.view()["error"])   # visible, not silent
        self.held(self.one(), targets=["o/art"])                 # another repository's name
        c = cfg(self.dir, autoMerge=True)                        # no mergeRepos key at all
        gh = self.one()
        self.assertEqual(mergehelp.MergeHelper(c, gh, self.lines.append, key_reader=lambda: "k").merge_green(), [])
        self.assertEqual(gh.posts, [])

    def test_an_entry_that_is_not_understood_does_not_stop_the_others(self):
        gh = self.one()
        h = self.helper(gh, ["o/*", {"repo": "o/r"}])
        h.merge_green()
        self.assertEqual(gh.posts, [self.PUT])
        self.assertIn("entry 1", h.view()["error"])

    def test_switches_that_keep_merging_off(self):
        for mh in ({"autoMerge": False}, {"autoMerge": "yes"}, {"enabled": False}, {"exclude": ["O/R"]},
                   {"projects": {"o/r": {"autoMerge": False}}},
                   {"autoMerge": False, "projects": {"o/r": {"autoMerge": True}}},           # a project cannot turn it on
                   {"targets": ["o/art"], "projects": {"o/r": {"autoMerge": True}}}):
            with self.subTest(mh):
                self.assertFalse(self.held(self.one(), **mh).merges("o/r", "main"))

    def test_prs_that_are_never_merged(self):
        fork = {"ref": "feature", "sha": A, "repo": {"full_name": "else/r"}}
        for over in ({"draft": True}, {"labels": [{"name": "Do-Not-Merge"}]}, {"state": "blocked"}, {"state": "behind"},
                     {"state": "unstable"}, {"state": "dirty"}, {"state": "unknown"}, {"user": {"login": "x[bot]", "type": "User"}},
                     {"user": {"login": "x", "type": "Bot"}}, {"head": fork}, {"head": {**fork, "repo": None}}):
            with self.subTest(over):
                self.held(self.one(**over))

    def test_a_branch_pushed_minutes_ago_waits(self):
        gh = self.one()
        gh.pushed = mergehelp.now_iso()
        self.assertEqual(self.held(gh).tried, {})

    def test_checks_that_do_not_allow_a_merge(self):
        def run(conclusion, status="completed"):
            return {"name": "Other", "status": status, "conclusion": conclusion}
        for runs, statuses, why in (
                ([], [], "no check has passed"),
                ([run("skipped")], [], "no check has passed"),
                ([run("skipped"), run("neutral")], [], "no check has passed"),
                ([OK, run(None, "queued")], [], "has not finished"),
                ([OK, run(None, "in_progress")], [], "has not finished"),
                ([OK, run("failure")], [], "ended failure"),
                ([OK, run("cancelled")], [], "ended cancelled"),
                ([OK, run("timed_out")], [], "ended timed_out"),
                ([OK, run("action_required")], [], "ended action_required"),
                ([OK, run(None)], [], "without a result"),
                ([OK, {}], [], "has not finished"),
                ([dict(OK, conclusion="failure"), OK], [], "ended failure"),      # two of one name are two checks
                ([OK], [{"context": "s", "state": "pending"}], "s is pending"),
                ([OK], [{"context": "s", "state": "failure"}], "s is failure"),
                ([OK], [{"context": "s", "state": "error"}], "s is error"),
                ([OK] * 120 + [run("failure")], [], "ended failure")):            # on the second page
            with self.subTest(why=why, runs=len(runs)):
                self.lines.clear()
                gh = self.one()
                gh.repos["o/r"].update(runs={A: runs}, statuses={A: statuses})
                h = self.held(gh, why)
                h.merge_green()
                self.assertEqual(sum(why in x for x in self.lines), 1)            # said once
                self.assertEqual(h.tried, {})                                     # and no try spent

    def test_checks_that_allow_it(self):
        for runs, statuses in (([OK, dict(OK, conclusion="skipped"), dict(OK, conclusion="neutral")], []),
                               ([], [{"context": "s", "state": "success"}]), ([OK] * 120, [])):
            gh = self.one()
            gh.repos["o/r"].update(runs={A: runs}, statuses={A: statuses})
            h = self.helper(gh)
            h.tried.clear()
            h.merge_green()
            self.assertEqual(gh.posts, [self.PUT])

    def test_an_older_commits_checks_do_not_count(self):
        gh = self.one(sha=B)
        gh.repos["o/r"]["runs"] = {A: [OK]}
        self.held(gh, "no check has passed")

    def test_a_repository_that_cannot_be_read_is_skipped_and_the_others_go_on(self):
        for broken, why in (("repos/o/art", "HTTP 502"), ("o/art/pulls?", "HTTP 502"), ("o/art/pulls/", "HTTP 502"),
                            (f"o/art/commits/{A}/check-runs", "checks could not be read"),
                            (f"o/art/commits/{A}/status", "checks could not be read")):
            with self.subTest(broken):
                self.lines.clear()
                gh = MultiGH({"o/art": {"prs": [person("o/art", 1)]}, "o/r": {"prs": [person("o/r", 1)]}}, broken=[broken])
                h = self.helper(gh, [{"repo": "o/art"}, {"repo": "o/r"}])
                h.tried.clear()
                h.merge_green()
                h.merge_green()
                self.assertEqual(gh.posts, [self.PUT])
                self.assertRegex(h.view()["error"], f"o/art skipped: .*{why}")
                self.assertEqual(sum("o/art skipped" in x for x in self.lines), 1)
                gh.broken.clear()                                 # it answers again: merged, and the notice goes
                h.merge_green()
                self.assertEqual((len(gh.posts), h.view()["error"]), (2, ""))

    def test_incomplete_answers_are_not_a_pass(self):
        gh = self.one()
        gh.counts = False                                         # no total_count
        self.held(gh, "did not give all")
        gh = self.one()
        real = gh.api

        def fewer(path, *a, **k):                                 # says there are more than it gives
            out = real(path, *a, **k)
            return {**out, "total_count": 5} if "check-runs" in path else out
        for api in (fewer, lambda path, *a, **k: None if "check-runs" in path else real(path, *a, **k)):
            self.lines.clear()
            gh.api = api
            self.held(gh, "did not give all")
        for info in (None, {}, []):
            self.lines.clear()
            gh = self.one()
            gh.repos["o/r"]["info"] = info
            self.held(gh, "default branch")

    def test_a_change_while_the_checks_are_read_stops_the_merge(self):
        for change in ({"head": {"ref": "feature", "sha": B, "repo": {"full_name": "o/r"}}}, {"draft": True}, {"base": {"ref": "other"}},
                       {"labels": [{"name": "do-not-merge"}]}, {"state": "closed"}, {"mergeable_state": "blocked"}):
            with self.subTest(change):
                gh = self.one()
                real = gh.api

                def late(path, *a, **k):
                    out = real(path, *a, **k)
                    if "/status?" in path:
                        gh.repos["o/r"]["prs"] = [{**person("o/r", 1), **change}]
                    return out
                gh.api = late
                self.assertEqual(self.held(gh).tried, {})

    def test_a_refused_merge_is_retried_after_the_wait_and_cleared_on_success(self):
        gh = self.one()
        real, refuse = gh.api, [True]

        def api(path, method="GET", *a, **k):
            if method == "PUT" and refuse:
                refuse.pop()
                raise RuntimeError("Head branch was modified")
            return real(path, method, *a, **k)
        gh.api = api
        h = self.helper(gh)
        h.merge_green()
        key = f"1:{A}:merge-green"
        self.assertEqual(h.errors[key]["n"], 1)
        h.merge_green()                                  # still inside the retry window
        self.assertEqual(gh.posts, [])
        h.errors[key]["at"] = "2000-01-01T00:00:00Z"
        h.merge_green()
        self.assertEqual(gh.posts, [self.PUT])
        self.assertNotIn(key, h.errors)

    def test_it_merges_even_when_the_api_limits_pause_fixing(self):
        gh = self.one()
        h = self.helper(gh)
        h._key = lambda: ""
        h._pass()
        self.assertEqual(gh.posts, [self.PUT])
        self.assertIn("API key", h.last_note)

    def test_the_merge_method_is_one_the_repository_allows(self):
        gh = self.one()
        gh.repos["o/r"]["info"] = {"default_branch": "main", "allow_merge_commit": False}
        self.helper(gh).merge_green()
        self.assertEqual(gh.posts[0][1]["merge_method"], "squash")


class FixingListTests(unittest.TestCase):
    """Which repositories are fixed; merging has its own list (MergeTests)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def helper(self, gh, watched=("o/r", "o/art", "o/site"), **mh):
        return mergehelp.MergeHelper(cfg(self.dir, **mh), gh, lambda *_: None, key_reader=lambda: "k",
                                     repos=lambda: list(watched))

    def test_own_watched_or_a_list(self):
        watched = ("o/art", "O/R", "o/site", "not a repo", "o/old")
        self.assertEqual(self.helper(MultiGH({}), watched).repos(), ["o/r"])
        self.assertEqual(self.helper(MultiGH({}), watched, repos="watched", exclude=["o/old"]).repos(), ["o/r", "o/art", "o/site"])
        self.assertEqual(self.helper(MultiGH({}), repos=["o/art"]).repos(), ["o/art"])
        broken = mergehelp.MergeHelper(cfg(self.dir, repos="watched"), MultiGH({}), lambda *_: None, key_reader=lambda: "k",
                                       repos=lambda: 1 / 0)
        self.assertEqual(broken.repos(), ["o/r"])        # Live not up yet: its own repository still goes on

    def test_projects_set_one_repositorys_base_and_switches(self):
        gh = MultiGH({"o/art": {"prs": [person("o/art", 4, base="develop", state="dirty")]}})
        h = self.helper(gh, repos="watched", projects={"O/Art": {"base": "develop"}, "o/site": {"fixChecks": False}})
        job = h.next_job()
        self.assertEqual((job["repo"], job["base"]), ("o/art", "develop"))
        self.assertFalse(h.opt("o/site", "fixChecks"))
        self.assertTrue(h.opt("o/art", "fixChecks"))
        h.set({"fixChecks": False})                      # the page's switch turns fixing off everywhere
        self.assertFalse(h.opt("o/art", "fixChecks"))

    def test_one_repository_github_cannot_answer_for_does_not_stop_the_others(self):
        gh = MultiGH({"o/site": {"prs": [person("o/site", 2, state="dirty")]}}, broken=("o/art",))
        job = self.helper(gh, repos="watched").next_job()
        self.assertEqual((job["repo"], job["base"], job["number"], job["kind"]), ("o/site", "main", 2, "conflict"))

    def test_a_conflict_in_another_repository_is_resolved_in_its_own_clone(self):
        d = self.dir
        origin = d / "origin.git"
        git(d, "init", "--bare", "-b", "main", str(origin))
        seed = d / "seed"
        git(d, "clone", str(origin), str(seed))
        (seed / "a.txt").write_text("one\n")
        git(seed, "add", "."); git(seed, "commit", "-m", "base"); git(seed, "push", "origin", "HEAD:main")
        git(seed, "checkout", "-b", "feature")
        (seed / "a.txt").write_text("one from the PR\n")
        git(seed, "commit", "-am", "pr"); git(seed, "push", "origin", "feature")
        sha = git(seed, "rev-parse", "HEAD")
        git(seed, "checkout", "main")
        (seed / "a.txt").write_text("one from main\n")
        git(seed, "commit", "-am", "main change"); git(seed, "push", "origin", "main")
        state = d / "state"
        gh = MultiGH({})
        real = subprocess.run

        def run(cmd, **kw):
            if cmd[0] == "claude":
                Path(kw["cwd"], "a.txt").write_text("one from main and the PR\n")
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"total_cost_usd": 0.1, "result": "Kept both."}), "")
            return real(cmd, **kw)
        h = mergehelp.MergeHelper(cfg(state), gh, lambda *_: None, run=run, key_reader=lambda: "k", repos=lambda: ["o/art"])
        work = h.work_root("o/art")
        self.assertNotEqual(work, h.work_root("o/r"))
        work.mkdir(parents=True)
        git(work, "clone", "--no-checkout", str(origin), str(work / "repo"))
        job = {"number": 7, "title": "t", "body": "", "head": "feature", "sha": sha, "kind": "conflict",
               "repo": "o/art", "base": "main"}
        self.assertEqual(h.do(job), "pushed")
        tip = git(origin, "rev-parse", "feature")
        self.assertEqual(git(origin, "show", f"{tip}:a.txt"), "one from main and the PR")
        self.assertEqual(gh.posts[0][0], "repos/o/art/issues/7/comments")
        self.assertIn("resolved the conflicts with main", gh.posts[0][1]["body"])
        self.assertIn("o/art#7:" + sha + ":conflict", h.tried)
        self.assertEqual(h.view()["runs"][0]["repo"], "o/art")


if __name__ == "__main__":
    unittest.main()

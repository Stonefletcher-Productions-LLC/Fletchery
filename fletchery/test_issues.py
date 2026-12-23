"""Issue catalog tests without GitHub or saved credentials."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from devwatch import GitHubError
from issues import Catalog


def repository(id_, name, **fields):
    return {"id": id_, "full_name": name, **fields}


def issue(id_, title, state="open", **fields):
    return {"id": id_, "number": id_, "title": title, "state": state,
            "updated_at": "2026-11-30T10:30:00Z", **fields}


class GitHub:
    def __init__(self, repos, issues):
        self.repos = repos
        self.issues = issues

    def get(self, path):
        prefix, query = path.split("?", 1)
        page = int(query.rsplit("&page=", 1)[1])
        rows = self.repos if prefix == "user/repos" else self.issues[prefix.split("/")[1] + "/" + prefix.split("/")[2]]
        if isinstance(rows, Exception):
            raise rows
        return rows[2 * (page - 1):2 * page]


class IssueCatalogTest(unittest.TestCase):
    def setUp(self):
        fixture = patch("issues.PAGE", 2)
        fixture.start()
        self.addCleanup(fixture.stop)

    def test_all_pages_accounts_and_states_excluding_pull_requests(self):
        primary = GitHub([repository(10, "Studio/Game"), repository(20, "Studio/Legacy", archived=True),
                          repository(30, "Outside/Collab")], {
            "Studio/Game": [issue(1, "Fix checkout"), issue(2, "A PR", pull_request={}),
                            issue(3, "Build docs", "closed"),
                            issue(4, r"Runner stuck in C:\Users\person", labels=[{"name": "build"}],
                                  assignees=[{"login": "robin"}])],
            "Studio/Legacy": [issue(5, "Archived repo issue")],
        })
        second = GitHub([repository(10, "studio/game"), repository(40, "Studio/Tools")],
                        {"Studio/Tools": [issue(6, "Tool release")]})
        c = Catalog({"first": primary, "second": second}, owners=["Studio"])
        c.refresh()
        view = c.view("all")
        self.assertEqual(view["repositories"], ["Studio/Game", "Studio/Legacy", "Studio/Tools"])
        self.assertEqual(view["total"], 5)
        self.assertEqual(c.view("closed")["groups"][0]["issues"][0]["number"], 3)
        rows = c.view(query="robin build")["groups"][0]["issues"]
        self.assertEqual([(r["number"], r["title"]) for r in rows], [(4, "Runner stuck in [a folder]")])
        self.assertEqual(rows[0]["url"], "https://github.com/Studio/Game/issues/4")

    def test_partial_read_retains_last_complete_rows_and_other_repositories(self):
        primary = GitHub([repository(10, "Studio/Game"), repository(20, "Studio/Tools")],
                         {"Studio/Game": [issue(1, "First issue")], "Studio/Tools": []})
        broken = GitHub(GitHubError(403, "missing sign-in"), {})
        c = Catalog({"first": primary, "second": broken})
        c.refresh()
        self.assertEqual(c.view()["failed_sources"], ["second"])
        primary.issues["Studio/Game"] = GitHubError(502, "temporary")
        primary.issues["Studio/Tools"] = [issue(2, "Second issue")]
        c.refresh()
        self.assertEqual(c.view()["failed_repos"], ["Studio/Game"])
        self.assertEqual(c.view()["total"], 2)
        primary.issues["Studio/Game"] = []
        c.refresh()
        self.assertEqual(c.view()["failed_repos"], [])
        self.assertEqual(c.view()["total"], 1)
        primary.issues["Studio/Tools"] = GitHubError(404, "no access")
        c.refresh()
        self.assertEqual(c.view()["total"], 0)

    def test_overview_is_bounded_and_one_repository_can_page_to_the_end(self):
        source = GitHub([repository(10, "Studio/Game")],
                        {"Studio/Game": [issue(i, "Issue") for i in range(1, 35)]})
        c = Catalog({"first": source})
        c.refresh()
        self.assertEqual(len(c.view()["groups"][0]["issues"]), 5)
        self.assertEqual(c.view(repo="studio/game", page=2)["total"], 34)
        self.assertEqual([r["number"] for r in c.view(repo="Studio/Game", page=2)["groups"][0]["issues"]], [4, 3, 2, 1])

    def test_low_request_budget_preserves_results_for_the_next_refresh(self):
        source = GitHub([repository(10, "Studio/Game")], {"Studio/Game": [issue(1, "First issue")]})
        c = Catalog({"first": source})
        c.refresh()
        source.remaining = 299
        c.refresh()
        self.assertEqual(c.view()["total"], 1)
        self.assertEqual(c.view()["failed_repos"], ["Studio/Game"])
        self.assertEqual(c.view()["failed_sources"], ["first"])


if __name__ == "__main__":
    unittest.main()

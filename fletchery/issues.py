"""On-demand, read-only GitHub issue catalog shared by the desktop and phone."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import re
import threading
import time

from devwatch import GitHubError, _scrub

REPO = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
PAGE = 100
REFRESH_SECONDS = 600
RESERVE_REQUESTS = 300


def pages(client, path):
    """Read a complete GitHub list. Guessed counts can silently lose pull-request-filtered issue pages."""
    rows, seen, page = [], set(), 1
    while True:
        if 0 <= getattr(client, "remaining", -1) < RESERVE_REQUESTS:
            raise GitHubError(0, "Waiting for the GitHub request limit to reset")
        batch = client.get(f"{path}&per_page={PAGE}&page={page}")
        if not isinstance(batch, list):
            raise GitHubError(0, "GitHub returned an incomplete issue catalog")
        for row in batch:
            key = row.get("id") if isinstance(row, dict) else None
            if type(key) is not int or not key > 0 or key in seen:
                raise GitHubError(0, "GitHub changed the issue catalog during pagination")
            rows.append(row)
            seen.add(key)
        if len(batch) < PAGE:
            return rows
        page += 1


def issue_rows(client, repo):
    rows = []
    for row in pages(client, f"repos/{repo}/issues?state=all&sort=created&direction=asc"):
        number = row.get("number")
        if "pull_request" in row or type(number) is not int or number < 1:
            continue
        rows.append({
            "number": number, "title": _scrub(row.get("title"), 250), "state": row.get("state"),
            "updated": _scrub(row.get("updated_at"), 30), "url": f"https://github.com/{repo}/issues/{number}",
            "labels": [_scrub(label.get("name"), 60) for label in row.get("labels") or [] if isinstance(label, dict)],
            "assignees": [_scrub(user.get("login"), 39) for user in row.get("assignees") or [] if isinstance(user, dict)],
        })
    return sorted(rows, key=lambda row: (row["updated"], row["number"]), reverse=True)


def may_reuse(client, error):
    return error.code not in (401, 403, 404, 410) or getattr(client, "wait_until", 0) > time.time()


class Catalog:
    def __init__(self, sources, owners=(), exclude=(), project_repo="", clock=time.monotonic):
        self.sources = sources
        self.owners = {name.lower() for name in owners}
        self.exclude = {name.lower() for name in exclude}
        self.project_repo = project_repo if REPO.fullmatch(project_repo) else ""
        self.clock = clock
        self.lock = threading.Lock()
        self.next_refresh = 0.0
        self.loading = False
        self.repositories = {}        # full name -> completed rows for that repository
        self.inventories = {}         # sign-in -> last complete repository inventory
        self.pending = set()
        self.failed = set()
        self.failed_sources = []
        self.updated = ""

    def _allowed(self, name):
        return (isinstance(name, str) and REPO.fullmatch(name) and name.lower() not in self.exclude
                and (not self.owners or name.split("/", 1)[0].lower() in self.owners
                     or name.lower() == self.project_repo.lower()))

    def _inventory(self):
        found, failed = {}, []
        for name, client in self.sources.items():
            try:
                repos = pages(client, "user/repos?affiliation=owner,collaborator,organization_member&sort=full_name&direction=asc")
                self.inventories[name] = repos
            except GitHubError as error:
                failed.append(name)
                if not may_reuse(client, error):
                    self.inventories.pop(name, None)
                repos = self.inventories.get(name, [])
            except ValueError:
                failed.append(name)
                self.inventories.pop(name, None)
                continue
            for repo in repos:
                full = repo.get("full_name")
                if self._allowed(full) and repo.get("has_issues") is not False:
                    found.setdefault(full.lower(), (full, []))[1].append(client)
        if self.project_repo and self._allowed(self.project_repo) and self.project_repo.lower() not in found:
            client = next(iter(self.sources.values()))
            try:
                repo = client.get(f"repos/{self.project_repo}")
                if isinstance(repo, dict) and self._allowed(repo.get("full_name")) and repo.get("has_issues") is not False:
                    full = repo["full_name"]
                    found[full.lower()] = (full, [client])
            except (GitHubError, ValueError):
                failed.append(self.project_repo)
        return dict(found.values()), failed

    def _read_repo(self, repo, clients):
        may_keep = False
        for client in clients:
            try:
                return issue_rows(client, repo), False, False
            except GitHubError as exc:
                may_keep |= may_reuse(client, exc)
            except ValueError:
                pass                    # unavailable sign-in
        return [], True, may_keep

    def refresh(self):
        try:
            repos, failed_sources = self._inventory()
            with self.lock:
                self.repositories = {name: self.repositories.get(name, []) for name in repos}
                self.failed_sources = failed_sources
                self.pending = set(repos)
                self.failed = set()
            with ThreadPoolExecutor(max_workers=4) as pool:
                work = {pool.submit(self._read_repo, repo, clients): repo for repo, clients in repos.items()}
                for job in as_completed(work):
                    repo = work[job]
                    rows, failed, may_keep = job.result()
                    with self.lock:
                        if not failed or not may_keep:
                            self.repositories[repo] = rows
                        if failed:
                            self.failed.add(repo)
                        self.pending.discard(repo)
            with self.lock:
                self.updated = datetime.now(timezone.utc).isoformat()
        finally:
            with self.lock:
                self.loading = False
                self.next_refresh = self.clock() + REFRESH_SECONDS

    def view(self, state="open", repo="", query="", page=1):
        with self.lock:
            if not self.loading and self.clock() >= self.next_refresh:
                self.loading = True
                threading.Thread(target=self.refresh, name="fletchery-issues", daemon=True).start()
            repos = self.repositories.copy()
            status = {"loading": self.loading, "updated": self.updated, "failed_sources": self.failed_sources,
                      "failed_repos": sorted(self.failed), "pending": len(self.pending)}
        terms = query.casefold().split()
        groups, options, total = [], [], 0
        for name, rows in sorted(repos.items(), key=lambda item: item[0].casefold()):
            options.append(name)
            if repo and name.casefold() != repo.casefold():
                continue
            matches = []
            for row in rows:
                if state != "all" and row["state"] != state:
                    continue
                if terms:
                    text = " ".join((name, f"#{row['number']}", row["title"], *row["labels"], *row["assignees"])).casefold()
                    if not all(term in text for term in terms):
                        continue
                matches.append(row)
            if matches:
                total += len(matches)
                start, size = ((page - 1) * 30, 30) if repo else (0, 5)
                groups.append({"repo": name, "total": len(matches), "issues": matches[start:start + size]})
        return {**status, "repositories": options, "groups": groups, "total": total}

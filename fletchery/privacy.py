"""What may leave the backend: credentials and folder paths taken out of any text, and projects that show only a summary.

`clean()` is for one short line (a title, a step, a message). `scrub_log()` is for the lines of a log. Both remove
credentials, folder paths, colour codes and control characters.

`Privacy` holds the projects and local-job sources whose detail stays on the PC:

    "live": {"detail": {"Lantern": "summary",
                        "Tidewater": {"level": "summary", "match": ["tide-"]}}}

A name is a project, an "Owner/Repo", or a local-job source. For it, no screen and no endpoint gets logs, paths, people,
thread text, branches, commits or file names, and no button works. The rule is applied to finished answers just before
they are sent, by looking for the names in them, so a new field cannot slip past it: when in doubt a row is left out.

Standard library only."""
from __future__ import annotations

import re

PATHS = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/]|\\\\)(?:[^\\/\r\n\"'<>|:*?]+[\\/])*[^\s\"'<>|]*"
                   r"|(?<![\w/.:])/(?:home|Users|root|mnt|opt|var|tmp|srv|etc)/[^\s\"'<>|]*")
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-_])")
# Control characters, and the invisible ones that can hide or reorder text.
CONTROL = re.compile("[\\x00-\\x08\\x0a-\\x1f\\x7f-\\x9f\\u200b-\\u200f\\u202a-\\u202e\\u2060-\\u2069\\ufeff]")
HIDDEN = "[hidden]"
SECRETS = [(re.compile(p, re.I if fold else 0), sub) for p, fold, sub in (
    (r"\b(?:gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,})", False, HIDDEN),
    (r"\bsk-[A-Za-z0-9_-]{12,}", False, HIDDEN),
    (r"\b(?:AKIA|ASIA)[A-Z0-9]{12,}", False, HIDDEN),
    (r"\bAIza[A-Za-z0-9_-]{20,}", False, HIDDEN),
    (r"\bxox[a-z]-[A-Za-z0-9-]{8,}", False, HIDDEN),
    (r"\bglpat-[A-Za-z0-9_-]{10,}", False, HIDDEN),
    (r"\bya29\.[A-Za-z0-9._-]{10,}", False, HIDDEN),
    (r"\bnpm_[A-Za-z0-9]{20,}", False, HIDDEN),
    (r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]*)?", False, HIDDEN),
    (r"_\|WARNING:-DO-NOT-SHARE\S*", False, HIDDEN),
    (r"https://(?:[a-z]+\.)?discord(?:app)?\.com/api/webhooks/\S+", True, HIDDEN),
    (r"https://hooks\.slack\.com/\S+", True, HIDDEN),
    (r"(\b[a-z][a-z0-9+.-]{1,15}://)[^\s/@]{1,300}@", True, r"\1" + HIDDEN + "@"),
    (r"([?&](?:sig|signature|token|access_token|key|x-amz-signature|x-amz-credential|x-amz-security-token)=)[^&\s\"']+",
     True, r"\1" + HIDDEN),
    (r"\b(authorization\s*[:=]\s*)(?:(?:bearer|basic|token)\s+)?\S+", True, r"\1" + HIDDEN),
    (r"\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}", True, r"\1" + HIDDEN),
    (r"((?:password|passwd|passphrase|pwd|secret|api[_-]?key|access[_-]?key|private[_-]?key|token|cookie|connection[_-]?string)"
     r"[\"']?\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;\"']+)", True, r"\1" + HIDDEN),
)]
# A cheap test first: most text holds none of these.
MAYBE = re.compile(r"gh[pousr]_|github_pat|sk-|AKIA|ASIA|AIza|xox|glpat|ya29|npm_|eyJ|WARNING:-DO|discord|slack|@|[?&]"
                   r"|authorization|bearer|pass|pwd|secret|key|token|cookie|connection", re.I)
PEM_BEGIN, PEM_END = re.compile(r"-----BEGIN [A-Z0-9 ]+-----"), re.compile(r"-----END [A-Z0-9 ]+-----")


def secrets_out(s: str) -> str:
    if MAYBE.search(s):
        for pattern, sub in SECRETS:
            s = pattern.sub(sub, s)
    return s


def clean(v, limit: int = 200) -> str | None:
    """One line of plain text, or None when there is none. Never raises, whatever `v` is."""
    if v is None or isinstance(v, (dict, list, bool)):
        return None
    s = CONTROL.sub(" ", ANSI.sub("", str(v)[:limit * 4 + 400]))
    if ":" in s or "/" in s or "\\" in s:
        s = PATHS.sub("[a folder]", s)
    s = " ".join(secrets_out(s).split())
    return (s[:limit - 1] + "…" if len(s) > limit else s) or None


def scrub_log(lines, width: int = 2000) -> list:
    """Log lines as plain text without credentials or folder paths. A private key is removed whole, also when the text
    starts in the middle of one."""
    out, inside = [], False
    for raw in lines:
        s = CONTROL.sub("", ANSI.sub("", str(raw).replace("\t", "    ")[:width * 4]))
        if PEM_BEGIN.search(s):
            inside = not PEM_END.search(s)
            out.append(HIDDEN)
        elif PEM_END.search(s):
            if not inside:          # the start was cut off: what came before may be key text
                out = [HIDDEN] * len(out)
            inside = False
            out.append(HIDDEN)
        elif inside:
            out.append(HIDDEN)
        else:
            s = secrets_out(PATHS.sub("[a folder]", s))
            out.append(s[:width - 1] + "…" if len(s) > width else s)
    return out


def web(v) -> str | None:
    s = str(v or "").strip()
    if not s.startswith("https://") or len(s) >= 500 or re.search(r"[\s\x00-\x1f\"'<>]", s) or "@" in s.split("/")[2]:
        return None
    return s


_DROP = object()


class Privacy:
    def __init__(self, conf=None, projects=None, log=None):
        """`conf` is live.detail; `projects` is live.projects ({"Name": ["Owner/Repo"]})."""
        self.names: dict[str, str] = {}       # term (lower case) -> the project's shown name
        if conf is not None and not isinstance(conf, dict):
            (log or (lambda line: None))('live: detail ignored: give {"Project": "summary"}')
            conf = {}
        for name, value in (conf or {}).items():
            level = value.get("level", "summary") if isinstance(value, dict) else value
            if level == "full" or not str(name).strip():
                continue                      # anything else hides: a typing mistake must not publish a project
            name = str(name).strip()[:140]
            shown = name.split("/")[-1]
            terms = [name, shown]
            for project, repos in (projects if isinstance(projects, dict) else {}).items():
                repos = [str(r) for r in repos] if isinstance(repos, list) else []
                if name.lower() == str(project).lower():
                    shown = str(project)
                    terms += [t for r in repos for t in (r, r.split("/")[-1])]
            if isinstance(value, dict) and isinstance(value.get("match"), list):
                terms += [t for t in value["match"][:20] if isinstance(t, str)]
            for t in terms:
                if len(t.strip()) >= 2:
                    self.names[t.strip().lower()] = shown
        words = sorted(self.names, key=len, reverse=True)
        # A term that ends in a dash ("tide-") is a prefix: what follows it does not matter.
        self._re = re.compile("|".join(r"(?<![a-z0-9])" + re.escape(t) + ("" if t[-1] in "-_/" else r"(?![a-z0-9])")
                                       for t in words), re.I) if words else None

    def __bool__(self) -> bool:
        return bool(self.names)

    def of(self, *values) -> str | None:
        """The hidden project any of these names or texts belongs to, as shown, or None."""
        if self._re is None:
            return None
        for v in values:
            hit = self._re.search(v) if v and isinstance(v, str) else None
            if hit:
                return self.names[hit.group(0).lower()]
        return None

    # ---- the older answers (Live, summary, history, issues) ----
    def prune(self, answer):
        """The same answer without anything about a hidden project. What a machine is busy with, and that an agent is
        working, stay as a name and a time: otherwise a busy machine would look free."""
        if not self.names or not isinstance(answer, (dict, list)):
            return answer
        return self._walk(answer, "", False)

    def mentions(self, node, depth: int = 0) -> bool:
        """Does anything in this data name a hidden project? Too deep to look through counts as yes."""
        if isinstance(node, str):
            return self.of(node) is not None
        if depth > 6:
            return True
        if isinstance(node, dict):
            return any(self.of(str(k)) or self.mentions(v, depth + 1) for k, v in node.items())
        return isinstance(node, list) and any(self.mentions(v, depth + 1) for v in node)

    def _walk(self, node, key: str, row: bool):
        """`row`: an entry of a list. A row with a mention in its own words goes whole; a container (the answer, a
        machine, a section of numbers) only loses the parts that mention it."""
        if isinstance(node, str):
            return _DROP if self.of(node) else node
        if isinstance(node, list):
            out = []
            for x in node:
                got = self._walk(x, key, True)
                if got is _DROP:
                    got = self._brief(x, key)
                if got is not _DROP:
                    out.append(got)
            return out
        if not isinstance(node, dict):
            return node
        whole = "repo" in node or "title" in node or row and not ({"activities", "labels", "workers"} & set(node)) and key != "projects"
        if whole and any(self.of(v) for v in node.values() if isinstance(v, str)):
            return _DROP
        out = {}
        for k, v in node.items():
            if self.of(str(k)):
                continue
            got = self._walk(v, str(k), False)
            if got is _DROP:
                got = v if k == "name" and key == "projects" else "" if isinstance(v, str) else None
            out[k] = got
        return out

    def _brief(self, x, key: str):
        if not isinstance(x, dict) or key not in ("activities", "building", "holds", "agents"):
            return _DROP
        name = self.of(*x.values()) or "Private work"
        if key == "agents":
            return {"agent": "Agent", "source": x.get("source"), "repo": "", "number": 0, "title": name, "url": "", "branch": "",
                    "state": x.get("state") if x.get("state") in ("Working", "Waiting", "Idle") else "Working",
                    "tone": x.get("tone") or "", "step": "", "where": "" if self.of(x.get("where")) else x.get("where") or "",
                    "checks": "", "last": x.get("last") or "", "since": x.get("since") or "", "active": bool(x.get("active"))}
        return {"kind": x.get("kind") or "working", "title": name, "since": x.get("since") or "", "detail": "",
                **{k: x[k] for k in ("machine", "position", "reservation_holder", "alive") if k in x and not self.of(x[k])}}

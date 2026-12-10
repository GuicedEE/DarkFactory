"""Board and issue operations shared by the orchestrator and the verifier.

Everything that writes to GitHub goes through :class:`Ops`, so the orchestration and verification logic can run
against :class:`MemoryOps` in tests and against :class:`GhOps` (the ``gh`` CLI) for real. Nothing here pushes
code, opens pull requests or changes repository settings.

Statuses are the board's Status option names: Backlog, Ready, In Progress, Blocked, In Review, Done, No Action.
"""
from __future__ import annotations

import json
import subprocess
from typing import Callable, Protocol

GhRunner = Callable[[list[str]], str]


class OpsError(RuntimeError):
    pass


class Ops(Protocol):
    def set_status(self, repo: str, number: int, status: str) -> None: ...
    def comment(self, repo: str, number: int, body: str) -> None: ...
    def comments(self, repo: str, number: int) -> list[str]: ...
    def issue_body(self, repo: str, number: int) -> str: ...
    # DarkFactory#15 (darkfactory/drive.py): the pause switch and the one-comment-per-run status comment.
    def issue_labels(self, repo: str, number: int) -> list[str]: ...
    def repo_variable(self, repo: str, name: str) -> str | None: ...
    def upsert_comment(self, repo: str, number: int, marker: str, body: str) -> str: ...


def run_gh(args: list[str]) -> str:
    r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise OpsError(f"gh {' '.join(args[:4])} failed: {r.stderr.strip()[:300]}")
    return r.stdout


class GhOps:
    """Real operations through the ``gh`` CLI for one org project board."""

    def __init__(self, owner: str, project: int, gh: GhRunner = run_gh):
        self.owner, self.project, self.gh = owner, project, gh
        self._meta: dict | None = None
        self._items: dict[tuple[str, int], str] | None = None

    def _load_meta(self) -> dict:
        if self._meta is None:
            fields = json.loads(self.gh(["project", "field-list", str(self.project), "--owner", self.owner, "--format", "json"]))["fields"]
            status = next(f for f in fields if f["name"] == "Status")
            proj = json.loads(self.gh(["project", "view", str(self.project), "--owner", self.owner, "--format", "json"]))["id"]
            self._meta = {"project_id": proj, "field_id": status["id"], "options": {o["name"]: o["id"] for o in status["options"]}}
        return self._meta

    def _item_id(self, repo: str, number: int) -> str:
        if self._items is None or (repo, number) not in self._items:
            data = json.loads(self.gh(["project", "item-list", str(self.project), "--owner", self.owner, "--limit", "500", "--format", "json"]))
            self._items = {(i["content"]["repository"].replace("https://github.com/", ""), i["content"]["number"]): i["id"]
                           for i in data["items"] if i.get("content", {}).get("number")}
        try:
            return self._items[(repo, number)]
        except KeyError:
            raise OpsError(f"{repo}#{number} is not on project {self.project}") from None

    def set_status(self, repo: str, number: int, status: str) -> None:
        m = self._load_meta()
        if status not in m["options"]:
            raise OpsError(f"unknown status {status!r}; options: {sorted(m['options'])}")
        self.gh(["project", "item-edit", "--id", self._item_id(repo, number), "--project-id", m["project_id"],
                 "--field-id", m["field_id"], "--single-select-option-id", m["options"][status]])

    def comment(self, repo: str, number: int, body: str) -> None:
        self.gh(["issue", "comment", str(number), "--repo", repo, "--body", body])

    def comments(self, repo: str, number: int) -> list[str]:
        out = self.gh(["issue", "view", str(number), "--repo", repo, "--json", "comments", "--jq", ".comments[].body"])
        return [out] if out.strip() else []

    def issue_body(self, repo: str, number: int) -> str:
        return self.gh(["issue", "view", str(number), "--repo", repo, "--json", "body", "--jq", ".body"])

    def issue_labels(self, repo: str, number: int) -> list[str]:
        out = self.gh(["issue", "view", str(number), "--repo", repo, "--json", "labels", "--jq", ".labels[].name"])
        return [line.strip() for line in out.splitlines() if line.strip()]

    def repo_variable(self, repo: str, name: str) -> str | None:
        """The value of a repository Actions variable, None when it is not set (404). Another failure, such as a missing
        permission, raises :class:`OpsError`: the caller decides what an unreadable variable means."""
        try:
            return self.gh(["api", f"repos/{repo}/actions/variables/{name}", "--jq", ".value"]).strip()
        except OpsError as exc:
            if "404" in str(exc) or "Not Found" in str(exc):
                return None
            raise

    def upsert_comment(self, repo: str, number: int, marker: str, body: str) -> str:
        """Post ``body`` as a comment whose first line is ``marker``, or replace the earlier comment that starts with it.
        Returns ``created`` or ``updated``. The comment is edited, never duplicated, so a re-run of the same run id is idempotent."""
        if not body.startswith(marker):
            raise OpsError("the comment must start with its marker")
        listing = self.gh(["api", f"repos/{repo}/issues/{number}/comments", "--paginate",
                           "--jq", r'.[] | "\(.id)\t" + (.body | split("\n")[0])'])
        for line in listing.splitlines():
            cid, _, first = line.partition("\t")
            if cid.isdigit() and first.strip() == marker:
                self.gh(["api", "-X", "PATCH", f"repos/{repo}/issues/comments/{cid}", "-f", f"body={body}"])
                return "updated"
        self.comment(repo, number, body)
        return "created"


class MemoryOps:
    """In-memory board for tests; records every call in ``log``."""

    def __init__(self, statuses: dict[tuple[str, int], str] | None = None, bodies: dict[tuple[str, int], str] | None = None):
        self.statuses = dict(statuses or {})
        self.bodies = dict(bodies or {})
        self._comments: dict[tuple[str, int], list[str]] = {}
        self.labels: dict[tuple[str, int], list[str]] = {}
        self.variables: dict[tuple[str, str], str] = {}
        self.log: list[tuple] = []

    def set_status(self, repo, number, status):
        self.statuses[(repo, number)] = status
        self.log.append(("status", repo, number, status))

    def comment(self, repo, number, body):
        self._comments.setdefault((repo, number), []).append(body)
        self.log.append(("comment", repo, number, body))

    def comments(self, repo, number):
        return list(self._comments.get((repo, number), []))

    def issue_body(self, repo, number):
        return self.bodies.get((repo, number), "")

    # -- DarkFactory#15: labels and variables are set by a test through these two dicts
    def issue_labels(self, repo, number):
        return list(self.labels.get((repo, number), []))

    def repo_variable(self, repo, name):
        return self.variables.get((repo, name))

    def upsert_comment(self, repo, number, marker, body):
        if not body.startswith(marker):
            raise OpsError("the comment must start with its marker")
        existing = self._comments.setdefault((repo, number), [])
        for i, text in enumerate(existing):
            if text.split("\n", 1)[0].strip() == marker:
                existing[i] = body
                self.log.append(("update_comment", repo, number, body))
                return "updated"
        self.comment(repo, number, body)
        return "created"

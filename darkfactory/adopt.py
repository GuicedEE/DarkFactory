"""Adoption kit (DarkFactory#16): make GitHub Actions the default runtime of a repository.

Two commands, both in docs/adopt.md:

``init``   writes the files an adopting repository needs into a **checkout directory**: the caller workflow
           (templates/dark-factory-caller.yml with the board, owner, tracking issue, pinned DarkFactory ref and the secret
           mapping filled in), the issue template, ``factory/routing.json`` (Claude unavailable, Codex for every role, the
           Codex delivery profile ``approved: false``), a starter ``factory/plan.json`` and ``factory/README.md``. It only
           writes files below the target directory. It never runs git, never pushes and never calls the API.
           Idempotent: a second run reports every file ``unchanged`` and writes nothing. A file the user edited since it
           was generated is never overwritten without ``--force``; ``--dry-run`` prints the plan and writes nothing.

``check``  read-only adoption checker for ``owner/repo`` (or a local checkout plus ``--repo``): one PASS, FAIL or UNKNOWN
           per requirement, each FAIL with the exact fix. UNKNOWN means the token cannot read what is needed ("needs
           permission"); it is never reported as a pass. Exit code 0 everything passes, 1 any FAIL, 2 only UNKNOWN.
           Secrets and variables are looked up by **name** only; no value is read into the report.

Nothing here installs the App, creates a secret or variable or changes a ruleset: those are protected maintainer actions
(docs/adopt.md lists the exact steps and their reverts). Python 3.11+, standard library only.

    python -m darkfactory adopt init TARGET_DIR [--board N] [--board-owner O] [--tracking-issue N] [--darkfactory-ref SHA [--allow-unpinned]]
                                     [--secret-convention guiced-agent] [--secret-map NAME=secrets.X|vars.X] [--force] [--dry-run]
    python -m darkfactory adopt check OWNER/REPO | DIR [--repo OWNER/REPO] [--json]
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from darkfactory import actions, runners
from darkfactory.router import PolicyError, validate_policy

APP_ID = 6007437
APP_SLUG = "guiced-agent-automation"
DEFAULT_DARKFACTORY_REPO = "GuicedEE/DarkFactory"
DOCS_URL = "https://github.com/GuicedEE/DarkFactory/blob/master/docs/adopt.md"

CALLER_PATH = ".github/workflows/dark-factory.yml"
ISSUE_TEMPLATE_PATH = ".github/ISSUE_TEMPLATE/dark-factory.md"
ROUTING_PATH = "factory/routing.json"
PLAN_PATH = "factory/plan.json"
README_PATH = "factory/README.md"
MANIFEST_PATH = "factory/.adopt-manifest.json"

WORKFLOW_SECRETS = ("DARK_FACTORY_APP_ID", "DARK_FACTORY_APP_PRIVATE_KEY", "CODEX_API_KEY")
CONVENTIONS: dict[str, dict[str, tuple[str, str]]] = {
    # The names the reusable workflow asks for.
    "dark-factory": {n: ("secrets", n) for n in WORKFLOW_SECRETS},
    # DevelopmentSuite: the App id is a repository variable, the key and the Codex key are secrets.
    "guiced-agent": {"DARK_FACTORY_APP_ID": ("vars", "GUICED_AGENT_APP_ID"),
                     "DARK_FACTORY_APP_PRIVATE_KEY": ("secrets", "GUICED_AGENT_APP_PRIVATE_KEY"),
                     "CODEX_API_KEY": ("secrets", "CODEX_API_KEY")},
}
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_LABEL = re.compile(r"^[\w.:/+@ -]+$")
_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$")
# Routing rules of docs/routing.example.json that name GuicedEE repositories or its board's workstreams.
_NOT_GENERIC_RULES = {"implementer-bom", "scenario-author-infrastructure", "implementer-freehand-trial"}


_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


class AdoptError(Exception):
    """A bad argument or an unusable DarkFactory checkout (exit 2)."""


def repo_root() -> Path:
    """The DarkFactory checkout this module runs from: the templates and the routing example live there, not in the package."""
    root = Path(__file__).resolve().parent.parent
    if not (root / "templates" / "dark-factory-caller.yml").is_file():
        raise AdoptError("templates/dark-factory-caller.yml was not found next to the darkfactory package: run this from a "
                         "DarkFactory checkout (`python -m darkfactory ...`, or `pip install -e .` there)")
    return root


def default_darkfactory_ref() -> str:
    """The full commit SHA the shipped caller template is pinned at: what init writes when --darkfactory-ref is not given."""
    text = (repo_root() / "templates" / "dark-factory-caller.yml").read_text(encoding="utf-8")
    m = re.search(r"^    uses: \S+/\.github/workflows/drive-board\.yml@([0-9a-f]{40})\s*$", text, re.M)
    if not m:
        raise AdoptError("templates/dark-factory-caller.yml is not pinned to a full commit SHA; pass --darkfactory-ref <SHA>")
    return m.group(1)


# -- secret mapping -------------------------------------------------------------------------------------------------------

def parse_secret_map(items: list[str], convention: str = "dark-factory") -> dict[str, tuple[str, str]]:
    """``NAME=SOURCE`` items on top of a convention. SOURCE is ``secrets.X``, ``vars.X`` or a bare ``X`` (a secret).
    NAME must be one of the three inputs of the reusable workflow. Raises AdoptError."""
    if convention not in CONVENTIONS:
        raise AdoptError(f"unknown --secret-convention {convention!r}; use one of {', '.join(CONVENTIONS)}")
    mapping = dict(CONVENTIONS[convention])
    for item in items:
        name, sep, source = item.partition("=")
        name, source = name.strip(), source.strip()
        if not sep or name not in WORKFLOW_SECRETS:
            raise AdoptError(f"--secret-map {item!r}: use NAME=secrets.X or NAME=vars.X with NAME one of {', '.join(WORKFLOW_SECRETS)}")
        kind, dot, ident = source.partition(".")
        if not dot:
            kind, ident = "secrets", source
        if kind not in ("secrets", "vars") or not _NAME.match(ident):
            raise AdoptError(f"--secret-map {item!r}: the source must be secrets.NAME, vars.NAME or NAME (letters, digits, underscore)")
        mapping[name] = (kind, ident)
    return mapping


# -- the files init writes ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class InitOptions:
    board: int | None = None
    board_owner: str | None = None
    tracking_issue: int | None = None
    darkfactory_ref: str = field(default_factory=default_darkfactory_ref)
    darkfactory_repo: str = DEFAULT_DARKFACTORY_REPO
    repo: str | None = None                       # owner/repo of the target, only for wording and the default owner
    runner_labels: tuple[str, ...] = ()
    secrets: dict[str, tuple[str, str]] = field(default_factory=lambda: dict(CONVENTIONS["dark-factory"]))
    allow_unpinned: bool = False                  # --allow-unpinned: accept a branch or tag instead of a full commit SHA

    @property
    def owner(self) -> str | None:
        return self.board_owner or (self.repo.split("/", 1)[0] if self.repo else None)

    def warnings(self) -> list[str]:
        out = []
        if self.board is None:
            out.append("--board is not set: the caller says `board: 0`, which the drive refuses. Set the project number.")
        if not self.owner:
            out.append(f"--board-owner is not set: the caller keeps the template's owner GuicedEE. Set it if the board is elsewhere.")
        if not _FULL_SHA.match(self.darkfactory_ref):
            out.append(f"--allow-unpinned: the reusable workflow is at {self.darkfactory_ref!r}, not a full commit SHA; an organisation that "
                       "requires SHA pinning will refuse it (`adopt check` reports it).")
        if self.tracking_issue is None:
            out.append("--tracking-issue is not set: Blocked reports and the board status go to the step summary only, and the "
                       "`factory-paused` label pause is off (the DARK_FACTORY_PAUSED variable still works).")
        return out


def _sub_once(pattern: str, repl: str, text: str, what: str) -> str:
    new, n = re.subn(pattern, lambda _m: repl, text, count=0, flags=re.M)
    if n != 1:
        raise AdoptError(f"templates/dark-factory-caller.yml changed: {what} matched {n} times, expected once. Update darkfactory/adopt.py.")
    return new


def render_caller(template: str, o: InitOptions) -> str:
    """The caller workflow: the template with the board, owner, pinned ref, tracking issue, runner labels and secret mapping."""
    if not _FULL_SHA.match(o.darkfactory_ref) and not o.allow_unpinned:
        raise AdoptError(f"--darkfactory-ref {o.darkfactory_ref!r} is not a full 40-character commit SHA: init writes only SHA-pinned "
                         "references. Pass the SHA, or --allow-unpinned to accept a branch or tag (organisations that require SHA pinning refuse it)")
    text = template.replace("\r\n", "\n")
    header = ["# Written by `python -m darkfactory adopt init` (https://github.com/GuicedEE/DarkFactory, docs/adopt.md).",
              "# Edit freely: a re-run leaves an edited file alone unless --force. `uses:` and `darkfactory-ref:` are one DarkFactory commit SHA;",
              "# to move it, see docs/actions.md#refreshing-the-pins in DarkFactory and change both together."]
    text = _sub_once(r"\A(?:#[^\n]*\n)+", "\n".join(header) + "\n", text, "the leading comment block")
    text = _sub_once(r"^      board: 13$", f"      board: {o.board if o.board is not None else 0}", text, "`board:`")
    text = _sub_once(r"^      board-owner: GuicedEE$",
                     f"      board-owner: {o.owner or 'GuicedEE'}"
                     + (f"\n      darkfactory-repository: {o.darkfactory_repo}" if o.darkfactory_repo != DEFAULT_DARKFACTORY_REPO else ""),
                     text, "`board-owner:`")
    text = _sub_once(r"^      darkfactory-ref: [0-9a-f]{40}$", f"      darkfactory-ref: {o.darkfactory_ref}", text, "`darkfactory-ref:`")
    text = _sub_once(r"^    uses: GuicedEE/DarkFactory/\.github/workflows/drive-board\.yml@[0-9a-f]{40}$",
                     f"    uses: {o.darkfactory_repo}/.github/workflows/drive-board.yml@{o.darkfactory_ref}", text, "`uses:`")
    if o.runner_labels:
        text = _sub_once(r"^      runner-labels: '\[\]'$", "      runner-labels: '" + json.dumps(list(o.runner_labels)) + "'", text, "`runner-labels:`")
    if o.tracking_issue is not None:
        text = _sub_once(r'^      # tracking-issue: "1"[^\n]*$',
                         f'      tracking-issue: "{o.tracking_issue}"   # receives the board status and Blocked comments; the label '
                         "factory-paused on it pauses the board", text, "the tracking-issue line")
    lines = "\n".join(f"      {n}: ${{{{ {o.secrets[n][0]}.{o.secrets[n][1]} }}}}" for n in WORKFLOW_SECRETS)
    text = _sub_once(r"^      DARK_FACTORY_APP_ID: .*\n      DARK_FACTORY_APP_PRIVATE_KEY: .*\n      CODEX_API_KEY: .*$", lines, text, "the secrets block")
    bad = actions.check_caller(text, allow_unpinned=o.allow_unpinned)
    if bad:
        raise AdoptError("the generated caller workflow breaks its own invariants: " + "; ".join(bad))
    return text


def starter_routing(example: dict) -> dict:
    """The starter routing policy from docs/routing.example.json: Claude disabled, Codex candidates only, the Codex
    ``delivery`` profile ``approved: false``. The optional Freehand provider, entry and rule are left out. Validated with the router before it is returned."""
    d = copy.deepcopy(example)
    d["description"] = ("Starter routing policy written by darkfactory adopt init. Claude is unavailable here "
                        "(providers.claude.enabled is false), so every role routes to Codex. The Codex delivery profile is "
                        "approved: false until the maintainer decides (docs/routing.md); until then the factory reports Blocked "
                        "instead of running. Model names are examples, not verified as available.")
    d["providers"]["claude"]["enabled"] = False
    # Freehand (DarkFactory#22) is optional and the maintainer's own decision: a starter has no Freehand provider, entry or rule
    d["providers"] = {k: v for k, v in d["providers"].items() if v.get("cli") != "freehand"}
    for profile in d["permission_profiles"].values():
        for name in [k for k in profile if k not in d["providers"]]:
            del profile[name]
    for profile in d["permission_profiles"].values():
        if "claude" in profile:
            profile["claude"]["approved"] = False
    d["permission_profiles"]["delivery"]["codex"]["approved"] = False
    d["independence"] = {"require": "model", "prefer_different_provider": False}
    d["rules"] = [r for r in d.get("rules", []) if r.get("id") not in _NOT_GENERIC_RULES]

    def codex_only(route: dict, where: str) -> None:
        route["candidates"] = [c for c in route["candidates"] if c.get("provider") == "codex"]
        if not route["candidates"]:
            raise AdoptError(f"docs/routing.example.json: {where} has no Codex candidate to keep")

    for role, route in d["defaults"].items():
        codex_only(route, f"defaults.{role}")
    for rule in d["rules"]:
        codex_only(rule["route"], f"rule {rule.get('id')}")
    try:
        validate_policy(d, "starter routing policy")
    except PolicyError as exc:
        raise AdoptError(f"the generated starter routing policy is invalid: {exc}") from exc
    return d


def starter_plan() -> dict:
    return {"defaults": {"agents_md": "AGENTS.md", "skills": "none"}, "repos": {}, "issues": {}}


ISSUE_TEMPLATE = """---
name: Dark Factory issue
about: A fully labelled specification a Dark Factory subagent can deliver without asking questions
title: ""
labels: dark-factory
---
<!--
Also needed on the project board before the factory will start this issue (python -m darkfactory.validate BOARD checks it):
one factory-* label, one `kind:` label, Workstream, Priority, Estimate (days), Forecast start and finish (working days),
and native blocked-by links that match the Prerequisites below. Set Status to Ready to start it.
-->
## Outcome

One or two sentences: what is true when this is done.

## Scope

What to build or change, and what not to touch.

## Prerequisites

None.

## Acceptance and evidence

- [ ] The specific, checkable result.
- [ ] All existing tests pass.
- [ ] Record exact revisions, commands, actual results and limitations on this issue, distinguishing local from CI evidence.

## Delivery

Owning repository: {repo}. Worked by a subagent in an isolated clone and pushed directly to the default branch of the owning
repository. Evidence is posted as a comment on this issue and the agent moves the board status. Never open a pull request or force-push. If direct delivery is rejected, record the rejection on the issue and set **Blocked**. Release, publication, deployment, deletion and secrets stop for the maintainer.

## Timeline

[Priority] · [Workstream] · [estimate] working days. Forecast [start] to [finish] on South African working days. Planned dates are unset. [Project link]
"""


def render_issue_template(o: InitOptions) -> str:
    return ISSUE_TEMPLATE.format(repo=o.repo or "this repository")


def render_readme(o: InitOptions) -> str:
    def src(name: str) -> str:
        kind, ident = o.secrets[name]
        return f"`{ident}` ({'repository or organisation variable' if kind == 'vars' else 'Actions secret'})"

    return f"""# Dark Factory in this repository

Written by `python -m darkfactory adopt init`; the full procedure, with every protected step and its revert, is
[docs/adopt.md]({DOCS_URL}) in DarkFactory.

## Board variables

| Setting | Value | Where |
| --- | --- | --- |
| Project board | {o.board if o.board is not None else 'NOT SET (board: 0)'} | `board:` in `.github/workflows/dark-factory.yml` |
| Board owner | {o.owner or 'GuicedEE (template default)'} | `board-owner:` |
| Tracking issue | {o.tracking_issue if o.tracking_issue is not None else 'none'} | `tracking-issue:` (receives the board status and Blocked comments; the label `factory-paused` on it pauses the board) |
| Reusable workflow | `{o.darkfactory_repo}@{o.darkfactory_ref}` | `uses:` and `darkfactory-ref:` |
| Runner labels | {', '.join(o.runner_labels) if o.runner_labels else 'none: GitHub-hosted (`ubuntu-latest`) only'} | `runner-labels:` or the variable `DARK_FACTORY_RUNNER_LABELS` |
| Pause switch | variable `DARK_FACTORY_PAUSED` = `true`, or the label `factory-paused` on the tracking issue | maintainer |

## Names the reusable workflow gets

| Input of the workflow | Taken from |
| --- | --- |
| `DARK_FACTORY_APP_ID` | {src('DARK_FACTORY_APP_ID')} |
| `DARK_FACTORY_APP_PRIVATE_KEY` | {src('DARK_FACTORY_APP_PRIVATE_KEY')} |
| `CODEX_API_KEY` | {src('CODEX_API_KEY')} |

Only names are written here. No value is ever stored in this repository.

## Files

- `.github/workflows/dark-factory.yml`: the caller. Merge it to the default branch (scheduled runs only start from there).
- `.github/ISSUE_TEMPLATE/dark-factory.md`: the issue template.
- `factory/routing.json`: the routing policy. Claude is unavailable; every role routes to Codex. The Codex `delivery` profile is
  `approved: false`: **a maintainer decision** (docs/routing.md). Until it is `true`, the factory reports Blocked and runs nothing.
- `factory/plan.json`: operator inputs per repository and issue (push mode, allowed paths). Empty: issues are held until it says
  where each may write.
- `factory/.adopt-manifest.json`: hashes of the generated files, so a re-run can tell an edited file from an untouched one.

## What the maintainer still does (protected, never done by the factory)

Install the App on this repository, create the secrets and variables above, let the App push to the default branch (ruleset bypass
or no protection), approve the Codex `delivery` profile. Check progress, read-only:
`python -m darkfactory adopt check OWNER/REPO`.
"""


# -- init ------------------------------------------------------------------------------------------------------------------

def _norm(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def _sha(data: bytes) -> str:
    return hashlib.sha256(_norm(data)).hexdigest()


@dataclass(frozen=True)
class FileResult:
    path: str
    status: str   # created | unchanged | updated | overwritten | skipped
    detail: str = ""


def desired_files(o: InitOptions) -> dict[str, str]:
    root = repo_root()
    template = (root / "templates" / "dark-factory-caller.yml").read_text(encoding="utf-8")
    try:
        example = json.loads((root / "docs" / "routing.example.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AdoptError(f"docs/routing.example.json cannot be read: {exc}") from exc
    dump = lambda d: json.dumps(d, indent=2, ensure_ascii=False) + "\n"  # noqa: E731
    return {CALLER_PATH: render_caller(template, o), ISSUE_TEMPLATE_PATH: render_issue_template(o),
            ROUTING_PATH: dump(starter_routing(example)), PLAN_PATH: dump(starter_plan()), README_PATH: render_readme(o)}


def _inside(root: Path, rel: str) -> Path:
    path = (root / rel).resolve()
    if not path.is_relative_to(root):
        raise AdoptError(f"{rel} resolves outside the target directory (a symbolic link?); refusing to write it")
    return path


def init(target: str | Path, o: InitOptions, *, force: bool = False, dry_run: bool = False) -> list[FileResult]:
    """Write the adoption files below ``target``. Never touches anything else, never runs git, never calls the API."""
    root = Path(target)
    if not root.is_dir():
        raise AdoptError(f"target {str(target)!r} is not an existing directory")
    root = root.resolve()
    wanted = {p: t.replace("\r\n", "\n").encode("utf-8") for p, t in desired_files(o).items()}
    manifest_path = _inside(root, MANIFEST_PATH)
    recorded: dict[str, str] = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8")).get("files", {})
            recorded = {k: v for k, v in loaded.items() if isinstance(k, str) and isinstance(v, str)}
        except (OSError, ValueError, AttributeError):
            recorded = {}
    results: list[FileResult] = []
    writes: dict[Path, bytes] = {}
    new_manifest = dict(recorded)
    for rel, data in wanted.items():
        path = _inside(root, rel)
        if not path.exists():
            results.append(FileResult(rel, "created"))
            writes[path] = data
            new_manifest[rel] = _sha(data)
            continue
        current = path.read_bytes()
        if _norm(current) == _norm(data):
            results.append(FileResult(rel, "unchanged"))
            new_manifest[rel] = _sha(data)
        elif recorded.get(rel) == _sha(current):
            results.append(FileResult(rel, "updated", "was generated and not edited since; the options changed"))
            writes[path] = data
            new_manifest[rel] = _sha(data)
        elif force:
            results.append(FileResult(rel, "overwritten", "edited since it was generated; --force"))
            writes[path] = data
            new_manifest[rel] = _sha(data)
        else:
            results.append(FileResult(rel, "skipped", "edited since it was generated or not written by init; kept (use --force to replace)"))
    manifest = (json.dumps({"version": 1, "note": "Written by darkfactory adopt init. SHA-256 of each generated file as written "
                            "(line endings normalised), so a re-run can tell an edited file from an untouched one.",
                            "files": dict(sorted(new_manifest.items()))}, indent=2) + "\n").encode("utf-8")
    if not manifest_path.exists():
        results.append(FileResult(MANIFEST_PATH, "created"))
        writes[manifest_path] = manifest
    elif _norm(manifest_path.read_bytes()) == manifest:
        results.append(FileResult(MANIFEST_PATH, "unchanged"))
    else:
        results.append(FileResult(MANIFEST_PATH, "updated"))
        writes[manifest_path] = manifest
    if not dry_run:
        for path, data in writes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "wb") as fh:          # bytes: LF line endings on every platform
                fh.write(data)
    return results


# -- the adoption checker --------------------------------------------------------------------------------------------------

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"
BLOCKING_RULES = ("pull_request", "required_status_checks", "update", "required_signatures", "merge_queue",
                  "required_deployments", "code_scanning", "workflows")
LEVELS = {"read": 1, "write": 2, "admin": 3}
REQUIRED_APP_PERMISSIONS = {"contents": "write", "issues": "write", "metadata": "read", "organization_projects": "write"}


@dataclass(frozen=True)
class Response:
    status: int                  # HTTP status; 0 when gh gave no answer
    body: object = None
    message: str = ""            # GitHub's own error message, never a credential


class Client(Protocol):
    def get(self, path: str) -> Response: ...


class GhClient:
    """The real client: ``gh api PATH`` (GET only). The token is whatever ``gh`` holds; it is never read or printed here."""

    def __init__(self, run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run):
        self._run = run

    def get(self, path: str) -> Response:
        try:
            r = self._run(["gh", "api", path], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                          stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return Response(0, None, type(exc).__name__)
        try:
            body = json.loads(r.stdout) if r.stdout.strip() else None
        except ValueError:
            body = None
        if r.returncode == 0:
            return Response(200, body)
        m = re.search(r"HTTP (\d{3})", (r.stderr or "") + (r.stdout or ""))
        message = body.get("message", "") if isinstance(body, dict) and isinstance(body.get("message"), str) else ""
        return Response(int(m.group(1)) if m else 0, None, message[:200])


@dataclass
class Check:
    id: str
    status: str
    detail: str
    fix: str = ""
    note: str = ""

    def as_dict(self) -> dict:
        d = {"id": self.id, "status": self.status, "detail": self.detail}
        if self.fix:
            d["fix"] = self.fix
        if self.note:
            d["note"] = self.note
        return d


@dataclass
class Report:
    target: str
    repository: str | None
    default_branch: str | None
    checks: list[Check]

    @property
    def exit_code(self) -> int:
        if any(c.status == FAIL for c in self.checks):
            return 1
        return 2 if any(c.status == UNKNOWN for c in self.checks) else 0

    def counts(self) -> dict[str, int]:
        return {s: sum(1 for c in self.checks if c.status == s) for s in (PASS, FAIL, UNKNOWN)}

    def as_dict(self) -> dict:
        return {"target": self.target, "repository": self.repository, "default_branch": self.default_branch,
                "ok": self.exit_code == 0, "exit_code": self.exit_code, "counts": self.counts(),
                "checks": [c.as_dict() for c in self.checks]}

    def render(self) -> str:
        head = f"Adoption check: {self.repository or self.target}" + (f" (default branch {self.default_branch})" if self.default_branch else "")
        lines = [head]
        for c in self.checks:
            lines.append(f"{c.status:<8} {c.id:<18} {c.detail}")
            if c.fix:
                lines.append(f"{'':<8} {'':<18} fix: {c.fix}")
            if c.note:
                lines.append(f"{'':<8} {'':<18} note: {c.note}")
        n = self.counts()
        lines.append(f"Result: {n[PASS]} pass, {n[FAIL]} fail, {n[UNKNOWN]} unknown (exit {self.exit_code})")
        return "\n".join(lines)


def _unreadable(r: Response) -> str:
    return f"HTTP {r.status}" if r.status else "no answer from gh"


def _paged(client: Client, path: str, key: str) -> tuple[list[dict] | None, Response]:
    """Every item of a paged list under ``key`` (None and the failing response when a page cannot be read)."""
    items: list[dict] = []
    sep = "&" if "?" in path else "?"
    for page in range(1, runners.MAX_PAGES + 1):
        r = client.get(f"{path}{sep}per_page=100&page={page}")
        if r.status != 200 or not isinstance(r.body, dict) or not isinstance(r.body.get(key), list):
            return None, r
        got = [x for x in r.body[key] if isinstance(x, dict)]
        items += got
        total = r.body.get("total_count")
        if not got or (isinstance(total, int) and len(items) >= total) or (not isinstance(total, int) and len(got) < 100):
            break
    return items, Response(200)


def _names(items: list[dict]) -> set[str]:
    """Only the ``name`` of each item: a variable's value, a secret's metadata and everything else is dropped here."""
    return {x["name"].upper() for x in items if isinstance(x.get("name"), str)}


class _Context:
    def __init__(self, client: Client, repo: str, mapping: dict[str, tuple[str, str]]):
        self.client, self.repo, self.mapping = client, repo, mapping
        self.owner, self.name = repo.split("/", 1)
        self.info: dict | None = None
        self.info_error = ""
        self.default_branch: str | None = None
        self.installation: dict | None = None
        self.actions_permissions: dict | None = None
        self._org_actions: tuple[bool, dict | None] | None = None

    def org_actions(self) -> dict | None:
        """The organisation's Actions policy, or None when it cannot be read (a user account, or no permission). Read once."""
        if self._org_actions is None:
            r = self.client.get(f"/orgs/{self.owner}/actions/permissions")
            self._org_actions = (True, r.body if r.status == 200 and isinstance(r.body, dict) else None)
        return self._org_actions[1]

    def load(self) -> None:
        r = self.client.get(f"/repos/{self.repo}")
        if r.status == 200 and isinstance(r.body, dict):
            self.info = r.body
            self.default_branch = r.body.get("default_branch") if isinstance(r.body.get("default_branch"), str) else None
        else:
            self.info_error = _unreadable(r)

    @property
    def private(self) -> bool:
        return bool(self.info and self.info.get("private"))


def _check_default_branch(ctx: _Context) -> Check:
    if ctx.info is None:
        return Check("default-branch", UNKNOWN, f"the repository could not be read ({ctx.info_error}): not found, or the token has no access",
                     note="needs a token that can read the repository")
    if ctx.info.get("archived"):
        return Check("default-branch", FAIL, "the repository is archived (read-only): nothing can be pushed",
                     f"unarchive it: https://github.com/{ctx.repo}/settings (Danger Zone > Unarchive this repository)")
    if not ctx.default_branch:
        return Check("default-branch", FAIL, "the repository has no default branch yet (empty repository)",
                     "push an initial commit to the default branch")
    return Check("default-branch", PASS, f"default branch `{ctx.default_branch}`")


def _check_actions_enabled(ctx: _Context) -> Check:
    r = ctx.client.get(f"/repos/{ctx.repo}/actions/permissions")
    if r.status != 200 or not isinstance(r.body, dict):
        return Check("actions-enabled", UNKNOWN, f"Actions settings could not be read ({_unreadable(r)})",
                     note="needs repository Administration: read (or admin access)")
    ctx.actions_permissions = r.body
    if r.body.get("enabled") is not True:
        policy = ""
        org = ctx.org_actions()
        if org and org.get("enabled_repositories") in ("selected", "none"):
            policy = (f" The organisation policy is enabled_repositories={org['enabled_repositories']!r}: add the repository at "
                      f"https://github.com/organizations/{ctx.owner}/settings/actions (Policies > Selected repositories).")
        return Check("actions-enabled", FAIL, "GitHub Actions is disabled for this repository" + (
                     f" (organisation policy: {org['enabled_repositories']})" if policy else ""),
                     f"protected maintainer step: enable it at https://github.com/{ctx.repo}/settings/actions (Actions permissions > Allow actions)."
                     + policy + " Revert: set it back.")
    allowed = r.body.get("allowed_actions")
    note = ""
    if allowed == "selected":
        note = ("allowed actions are limited to a selected list: it must include actions/checkout, actions/setup-python, "
                "actions/setup-node, actions/create-github-app-token and the DarkFactory reusable workflow (not checked)")
    return Check("actions-enabled", PASS, f"Actions is enabled (allowed actions: {allowed})", note=note)


def _unpinned_uses(workflow_text: str) -> list[str]:
    """External ``uses:`` references that are not pinned to a full-length commit SHA (same rule as ``actions.unpinned_uses``)."""
    out = []
    for m in re.finditer(r"^\s*(?:-\s+)?uses:\s*([^\s#]+)", workflow_text, re.M):
        ref = m.group(1).strip("'\"")
        if ref.startswith("./") or ref.startswith("docker://"):
            continue
        name, _, version = ref.partition("@")
        if not actions.FULL_SHA.match(version):
            out.append(ref)
    return out


def _check_sha_pinning(ctx: _Context, caller_text: str | None) -> Check:
    """When the repository or organisation requires actions to be pinned to a full commit SHA, the caller's ``uses:`` and every
    action the reusable workflow uses must be."""
    perm = ctx.actions_permissions
    if perm is None:
        return Check("sha-pinning", UNKNOWN, "the Actions settings could not be read, so whether SHA pinning is required is not known")
    org = ctx.org_actions()
    # A repository with Actions disabled reports false even when its organisation requires pinning, so ask the organisation too.
    if perm.get("sha_pinning_required") is not True and not (org and org.get("sha_pinning_required") is True):
        return Check("sha-pinning", PASS, "actions need not be pinned to a full commit SHA",
                     note="" if org is not None else "the organisation policy could not be read; a repository with Actions disabled reports false even when the organisation requires pinning")
    where = "the organisation" if org and org.get("sha_pinning_required") is True and perm.get("sha_pinning_required") is not True else "this repository"
    m = re.search(r"uses:\s*(\S*)/\.github/workflows/drive-board\.yml@(\S+)", caller_text or "")
    df_repo, ref = (m.group(1), m.group(2)) if m else (DEFAULT_DARKFACTORY_REPO, default_darkfactory_ref())
    problems = []
    if not m:
        problems.append("there is no caller yet (run `adopt init`, which pins a full commit SHA)")
    elif not _FULL_SHA.match(ref):
        problems.append(f"the caller pins the reusable workflow to `{ref}`, not a full commit SHA")
    r = ctx.client.get(f"/repos/{df_repo}/contents/.github/workflows/drive-board.yml?ref={ref}")
    inner: list[str] | None = None
    if r.status == 200 and isinstance(r.body, dict):
        try:
            inner = _unpinned_uses(base64.b64decode(r.body.get("content", "")).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            inner = None
    if inner:
        problems.append(f"the reusable workflow at `{ref}` uses actions that are not pinned: {', '.join(sorted(set(inner)))}")
    fix = (f"protected maintainer decision: either re-run init with --darkfactory-ref <a full 40-character DarkFactory commit SHA> whose "
           f"drive-board.yml pins every action to a SHA (drive-board.yml pins them since DarkFactory#17: docs/actions.md#refreshing-the-pins), "
           f"or switch off 'Require actions to be pinned to a full-length commit SHA' at https://github.com/{ctx.repo}/settings/actions "
           f"(organisation policy: https://github.com/organizations/{ctx.owner}/settings/actions). Revert: switch it back on")
    if problems:
        return Check("sha-pinning", FAIL, f"SHA pinning is required by {where} and " + "; ".join(problems), fix)
    if inner is None:
        return Check("sha-pinning", UNKNOWN, f"SHA pinning is required by {where}; drive-board.yml at `{ref}` could not be read to check its actions "
                     f"({_unreadable(r)})")
    return Check("sha-pinning", PASS, f"SHA pinning is required by {where} and the caller and drive-board.yml at `{ref[:12]}` pin every action to a full SHA")


def _check_caller(ctx: _Context, path: str, local_text: str | None) -> tuple[Check, str | None]:
    """The caller on the default branch. Returns the check and the caller text when it could be read."""
    fix = (f"python -m darkfactory adopt init <checkout of {ctx.repo}> --board N --board-owner O, review the diff, then commit and "
           f"push `{path}` to the default branch (scheduled runs only start from the default branch)")
    if ctx.info is None or not ctx.default_branch:
        text = local_text
        if text is None:
            return Check("caller-workflow", UNKNOWN, "the default branch is not known, so the caller cannot be looked up"), None
        return _local_caller(text, path), text
    r = ctx.client.get(f"/repos/{ctx.repo}/contents/{path}?ref={ctx.default_branch}")
    if r.status == 404:
        return Check("caller-workflow", FAIL, f"`{path}` is not on `{ctx.default_branch}`", fix), None
    if r.status != 200 or not isinstance(r.body, dict):
        return Check("caller-workflow", UNKNOWN, f"`{path}` could not be read ({_unreadable(r)})", note="needs repository Contents: read"), None
    try:
        text = base64.b64decode(r.body.get("content", "")).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return Check("caller-workflow", FAIL, f"`{path}` exists on `{ctx.default_branch}` but is not readable text", fix), None
    if not re.search(r"uses:\s*\S*drive-board\.yml@\S+", text):
        return Check("caller-workflow", FAIL, f"`{path}` exists on `{ctx.default_branch}` but does not call drive-board.yml", fix), text
    bad = actions.check_caller(text)
    if bad:
        return Check("caller-workflow", FAIL, f"`{path}` on `{ctx.default_branch}` breaks the caller invariants: " + "; ".join(bad[:3])
                     + (f" (and {len(bad) - 3} more)" if len(bad) > 3 else ""), "compare it with templates/dark-factory-caller.yml, or re-run init with --force"), text
    return Check("caller-workflow", PASS, f"`{path}` is on `{ctx.default_branch}` and calls drive-board.yml"), text


def _local_caller(text: str, path: str) -> Check:
    bad = actions.check_caller(text)
    detail = (f"the local `{path}` is valid" if not bad else f"the local `{path}` breaks the caller invariants: " + "; ".join(bad[:3]))
    return Check("caller-workflow", FAIL if bad else UNKNOWN, detail + "; whether it is on the default branch is not known",
                 "" if not bad else "re-run init with --force", "pass --repo OWNER/REPO to check the default branch")


def _glob(pattern: str, text: str) -> bool:
    """GitHub ref patterns: ``*`` stays inside one path segment, ``**`` crosses them."""
    rx, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            rx, i = rx + ".*", i + 2
            continue
        c = pattern[i]
        rx += "[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c)
        i += 1
    return re.fullmatch(rx, text) is not None


def _ref_hit(patterns: object, branch: str) -> bool:
    full = f"refs/heads/{branch}"
    return isinstance(patterns, list) and any(isinstance(p, str) and (p in ("~ALL", "~DEFAULT_BRANCH") or _glob(p, full)) for p in patterns)


def _applies_to(conditions: object, branch: str) -> bool:
    """Whether a ruleset's ``ref_name`` condition covers the default branch (``~DEFAULT_BRANCH`` and ``~ALL`` cover it)."""
    ref = conditions.get("ref_name") if isinstance(conditions, dict) else None
    if not isinstance(ref, dict):
        return True
    return _ref_hit(ref.get("include"), branch) and not _ref_hit(ref.get("exclude"), branch)


def _app_bypasses(ruleset: dict, app_id: int) -> bool:
    return any(isinstance(a, dict) and a.get("actor_type") == "Integration" and a.get("actor_id") == app_id
               and a.get("bypass_mode") == "always" for a in ruleset.get("bypass_actors") or [])


def _check_rulesets(ctx: _Context) -> Check:
    if not ctx.default_branch:
        return Check("ruleset-bypass", UNKNOWN, "the default branch is not known")
    r = ctx.client.get(f"/repos/{ctx.repo}/rulesets?per_page=100")
    if r.status != 200 or not isinstance(r.body, list):
        return Check("ruleset-bypass", UNKNOWN, f"unknown: needs permission to read rulesets ({_unreadable(r)}); a pass cannot be claimed",
                     note=f"give the token repository Administration: read, then re-run; or read https://github.com/{ctx.repo}/settings/rules by hand")
    blockers: list[str] = []
    ok: list[str] = []
    unreadable: list[str] = []
    other = 0
    for rs in r.body:
        if not isinstance(rs, dict) or rs.get("target") != "branch" or rs.get("enforcement") != "active":
            other += 1
            continue
        d = ctx.client.get(f"/repos/{ctx.repo}/rulesets/{rs.get('id')}")
        label = f"`{rs.get('name')}` (id {rs.get('id')})"
        if d.status != 200 or not isinstance(d.body, dict):
            unreadable.append(f"{label}: {_unreadable(d)}")
            continue
        detail = d.body
        if not _applies_to(detail.get("conditions"), ctx.default_branch):
            continue
        types = [x.get("type") for x in detail.get("rules") or [] if isinstance(x, dict)]
        blocking = [t for t in types if t in BLOCKING_RULES]
        if not blocking:
            continue
        if "bypass_actors" not in detail:
            unreadable.append(f"{label}: the bypass list is not visible to this token")
        elif _app_bypasses(detail, APP_ID):
            ok.append(label)
        else:
            blockers.append(f"{label} requires {', '.join(sorted(set(blocking)))} and does not list the App as an 'always' bypass actor")
    if blockers:
        first = blockers[0].split(" requires")[0]
        return Check("ruleset-bypass", FAIL, "; ".join(blockers),
                     f"protected maintainer step: https://github.com/{ctx.repo}/settings/rules > {first.split(' (')[0].strip('`')} > Bypass list > "
                     f"Add bypass > the {APP_SLUG} App (id {APP_ID}) > Always. Revert: remove that actor (docs/adopt.md)",
                     "; ".join(unreadable))
    if unreadable:
        return Check("ruleset-bypass", UNKNOWN, "unknown: " + "; ".join(unreadable),
                     note="needs repository Administration: read to see rulesets and their bypass lists")
    if ok:
        return Check("ruleset-bypass", PASS, f"{len(ok)} ruleset(s) that block a direct push to `{ctx.default_branch}` list the App (id {APP_ID}) as bypass actor 'always': "
                     + ", ".join(ok))
    return Check("ruleset-bypass", PASS, f"no active ruleset blocks a direct push to `{ctx.default_branch}`")


def _check_classic(ctx: _Context) -> Check:
    if not ctx.default_branch:
        return Check("classic-protection", UNKNOWN, "the default branch is not known")
    r = ctx.client.get(f"/repos/{ctx.repo}/branches/{ctx.default_branch}/protection")
    if r.status == 404 and "not protected" in r.message.lower():
        return Check("classic-protection", PASS, f"`{ctx.default_branch}` has no classic branch protection")
    if r.status == 403 and "upgrade" in r.message.lower():
        return Check("classic-protection", PASS, "branch protection is not available on this plan, so none exists")
    if r.status != 200 or not isinstance(r.body, dict):
        return Check("classic-protection", UNKNOWN, f"unknown: needs permission to read branch protection ({_unreadable(r)}); a pass cannot be claimed",
                     note="needs repository Administration: read")
    p = r.body
    blockers = []
    pr = p.get("required_pull_request_reviews")
    if isinstance(pr, dict):
        apps = (pr.get("bypass_pull_request_allowances") or {}).get("apps") or []
        if not any(isinstance(a, dict) and a.get("slug") == APP_SLUG for a in apps):
            blockers.append("requires pull request reviews and does not allow the App to bypass them")
    if p.get("required_status_checks"):
        blockers.append("requires status checks, which a direct push cannot satisfy")
    res = p.get("restrictions")
    if isinstance(res, dict) and not any(isinstance(a, dict) and a.get("slug") == APP_SLUG for a in res.get("apps") or []):
        blockers.append("restricts who may push and does not list the App")
    if (p.get("lock_branch") or {}).get("enabled"):
        blockers.append("is locked (read-only)")
    if blockers:
        return Check("classic-protection", FAIL, f"classic protection of `{ctx.default_branch}` " + "; ".join(blockers),
                     f"protected maintainer step: https://github.com/{ctx.repo}/settings/branches > edit the `{ctx.default_branch}` rule: add the "
                     f"{APP_SLUG} App to 'Allow specified actors to bypass required pull requests' (or the push allow list), or move the "
                     "rule to a ruleset with the App as bypass actor. Revert: remove the App from that list (docs/adopt.md)")
    return Check("classic-protection", PASS, f"classic protection of `{ctx.default_branch}` does not block the App")


def _load_installation(ctx: _Context) -> Check | None:
    """Look the App up in the organisation's installations. Returns a finished check when it cannot be decided."""
    r = ctx.client.get(f"/orgs/{ctx.owner}/installations?per_page=100")
    if r.status != 200 or not isinstance(r.body, dict) or not isinstance(r.body.get("installations"), list):
        return Check("app-installed", UNKNOWN, f"unknown: the installations of `{ctx.owner}` could not be read ({_unreadable(r)}): needs an "
                     "organisation owner, or the owner is a user account", note=f"read https://github.com/organizations/{ctx.owner}/settings/installations by hand")
    for inst in r.body["installations"]:
        if isinstance(inst, dict) and (inst.get("app_id") == APP_ID or inst.get("app_slug") == APP_SLUG):
            ctx.installation = inst
            return None
    return Check("app-installed", FAIL, f"the {APP_SLUG} App is not installed on `{ctx.owner}`",
                 f"protected maintainer step: an organisation owner installs it at https://github.com/apps/{APP_SLUG} > Install > `{ctx.owner}` > this "
                 "repository (docs/adopt.md). Revert: Settings > GitHub Apps > Configure > Uninstall, or remove the repository from it")


def _check_app_installed(ctx: _Context, early: Check | None) -> Check:
    if early is not None:
        return early
    inst = ctx.installation or {}
    if inst.get("suspended_at"):
        return Check("app-installed", FAIL, f"the {APP_SLUG} installation on `{ctx.owner}` is suspended",
                     f"unsuspend it at https://github.com/organizations/{ctx.owner}/settings/installations/{inst.get('id')}")
    if inst.get("repository_selection") == "all":
        return Check("app-installed", PASS, f"the {APP_SLUG} App is installed on all repositories of `{ctx.owner}` (installation {inst.get('id')})")
    r = ctx.client.get(f"/user/installations/{inst.get('id')}/repositories?per_page=100")
    if r.status == 200 and isinstance(r.body, dict) and isinstance(r.body.get("repositories"), list):
        if any(isinstance(x, dict) and str(x.get("full_name", "")).lower() == ctx.repo.lower() for x in r.body["repositories"]):
            return Check("app-installed", PASS, f"the {APP_SLUG} App is installed on `{ctx.repo}` (selected repositories)")
        return Check("app-installed", FAIL, f"the {APP_SLUG} App is installed on `{ctx.owner}` for selected repositories, but not on `{ctx.repo}`",
                     f"protected maintainer step: https://github.com/organizations/{ctx.owner}/settings/installations/{inst.get('id')} > Repository access > "
                     "add this repository. Revert: remove it from the list (docs/adopt.md)")
    return Check("app-installed", UNKNOWN, f"unknown: the App is installed on `{ctx.owner}` for selected repositories and this token cannot list them ({_unreadable(r)})",
                 note=f"read https://github.com/organizations/{ctx.owner}/settings/installations/{inst.get('id')} by hand")


def _check_app_permissions(ctx: _Context) -> Check:
    if ctx.installation is None:
        return Check("app-permissions", UNKNOWN, "the App installation was not found, so its permissions are not known")
    have = ctx.installation.get("permissions")
    if not isinstance(have, dict):
        return Check("app-permissions", UNKNOWN, "the installation does not report its permissions to this token")
    short = [f"{k}: {need} (has {have.get(k, 'none')})" for k, need in REQUIRED_APP_PERMISSIONS.items()
             if LEVELS.get(have.get(k), 0) < LEVELS[need]]
    if short:
        return Check("app-permissions", FAIL, "the installation lacks: " + "; ".join(short),
                     f"protected maintainer step: change the App's permissions (https://github.com/settings/apps/{APP_SLUG} > Permissions & events), then an "
                     f"organisation owner approves them at https://github.com/organizations/{ctx.owner}/settings/installations/{ctx.installation.get('id')}. "
                     "Revert: lower the permission and approve again (docs/adopt.md)")
    note = "" if LEVELS.get(have.get("actions"), 0) >= 2 else "optional: Actions write lets the successor run be dispatched as the App; without it github-actions[bot] dispatches"
    return Check("app-permissions", PASS, "the installation has Contents write, Issues write, Metadata read and Organization Projects write", note=note)


def _credential(ctx: _Context, check_id: str, workflow_name: str) -> Check:
    kind, name = ctx.mapping[workflow_name]
    noun = "secret" if kind == "secrets" else "variable"
    plural = "secrets" if kind == "secrets" else "variables"
    want = name.upper()
    label = f"{noun} `{name}`" + ("" if name == workflow_name else f" (for `{workflow_name}`)")
    if kind == "secrets":
        fix_set = (f"protected maintainer step: create it at https://github.com/{ctx.repo}/settings/secrets/actions"
                   + (", from the App's private key (.pem) in its settings" if workflow_name.endswith("KEY") and "APP" in workflow_name else "")
                   + (", or share the existing organisation secret with this repository (Organisation settings > Secrets > Repository access)" if workflow_name == "CODEX_API_KEY" else "")
                   + f". Revert: delete it (`gh secret delete {name} --repo {ctx.repo}`). If the repository already has this under another name, "
                   "map it in the caller's `secrets:` block (init --secret-map) instead")
    else:
        fix_set = (f"protected maintainer step: create the variable at https://github.com/{ctx.repo}/settings/variables/actions "
                   f"(`gh variable set {name} --repo {ctx.repo} --body <the App's client id>`; the client id is not secret). Revert: `gh variable delete {name} --repo {ctx.repo}`. If it already exists under another name, map that in the caller's `secrets:` block (init --secret-map)")
    repo_items, r1 = _paged(ctx.client, f"/repos/{ctx.repo}/actions/{plural}", plural)
    if repo_items is not None and want in _names(repo_items):
        return Check(check_id, PASS, f"{label} exists in the repository")
    inherited, r2 = _paged(ctx.client, f"/repos/{ctx.repo}/actions/organization-{plural}", plural)
    if inherited is not None and want in _names(inherited):
        return Check(check_id, PASS, f"{label} is an organisation {noun} available to this repository")
    org_items, r3 = _paged(ctx.client, f"/orgs/{ctx.owner}/actions/{plural}", plural)
    reason = ""
    if org_items is not None:
        for it in org_items:
            if isinstance(it.get("name"), str) and it["name"].upper() == want:
                vis = it.get("visibility")
                if vis == "all" or (vis == "private" and ctx.private):
                    return Check(check_id, PASS, f"{label} is an organisation {noun} visible to {'all' if vis == 'all' else 'private'} repositories")
                if vis == "selected" and isinstance(it.get("selected_repositories_url"), str):
                    sel, rs = _paged(ctx.client, "/" + it["selected_repositories_url"].split("api.github.com/", 1)[-1].lstrip("/"), "repositories")
                    if sel is None:
                        return Check(check_id, UNKNOWN, f"unknown: the organisation {noun} `{name}` is limited to selected repositories and the list cannot be read ({_unreadable(rs)})")
                    if any(str(x.get("full_name", "")).lower() == ctx.repo.lower() for x in sel):
                        return Check(check_id, PASS, f"{label} is an organisation {noun} selected for this repository")
                reason = f"; an organisation {noun} of that name exists but its visibility ({vis}) excludes this repository"
                break
    readable = [x is not None for x in (repo_items, inherited, org_items)]
    if not any(readable):
        return Check(check_id, UNKNOWN, f"unknown: {plural} cannot be read ({_unreadable(r1)}): needs repository Administration or {plural} read",
                     note="names only are ever read; no value is shown")
    if repo_items is None and inherited is None:
        return Check(check_id, UNKNOWN, f"unknown: the repository's {plural} cannot be read ({_unreadable(r1)}), and the organisation list does not include it")
    return Check(check_id, FAIL, f"{label} was not found{reason}", fix_set)


def _registered_runners(ctx: _Context) -> tuple[list[dict], list[str]]:
    runners_found: dict[object, dict] = {}
    errors: list[str] = []

    def lookup(path: str) -> dict:
        r = ctx.client.get(path)
        if r.status != 200 or not isinstance(r.body, dict):
            raise runners.LookupUnavailable(path.split("?", 1)[0], r.status or None)
        return r.body

    for scope in (f"/repos/{ctx.repo}/actions/runners", f"/orgs/{ctx.owner}/actions/runners"):
        try:
            for rn in runners.list_runners(lookup, scope):
                runners_found.setdefault(rn.get("id", (scope, len(runners_found))), rn)
        except runners.LookupUnavailable as exc:
            errors.append(str(exc))
    return list(runners_found.values()), errors


def _check_runner(ctx: _Context, labels: list[str], require_self_hosted: bool) -> Check:
    wanted = runners.with_self_hosted(labels)
    found, errors = _registered_runners(ctx)
    if len(errors) == 2:
        return Check("runner", UNKNOWN, "unknown: the runner lists cannot be read (" + "; ".join(errors) + ")",
                     note="needs repository Administration: read and organisation Self-hosted runners: read; without them the workflow falls back to GitHub-hosted in `auto` mode")
    online = [x for x in found if runners.matches(x, wanted)]
    partial = f" (could not read: {'; '.join(errors)})" if errors else ""
    if online:
        busy = sum(1 for x in online if x.get("busy") is True)
        return Check("runner", PASS, f"{len(online)} online self-hosted runner(s) carry [{', '.join(wanted)}] ({busy} busy){partial}")
    if require_self_hosted:
        return Check("runner", FAIL, f"no online self-hosted runner carries [{', '.join(wanted)}]; {len(found)} registered{partial}",
                     "protected maintainer step: register a runner with those labels (Settings > Actions > Runners > New self-hosted runner) and keep it online. Revert: remove the runner")
    if not found:
        return Check("runner", PASS, "GitHub-hosted only: no self-hosted runner is registered; jobs run on ubuntu-latest" + partial,
                     note="register a runner and set runner-labels or DARK_FACTORY_RUNNER_LABELS to use it (docs/actions.md#choosing-the-runner)")
    return Check("runner", PASS, f"{len(found)} self-hosted runner(s) registered, none online with [{', '.join(wanted)}]: `auto` mode runs on ubuntu-latest" + partial)


def run_checks(client: Client, repo: str, *, workflow: str = CALLER_PATH, local_caller: str | None = None,
               mapping: dict[str, tuple[str, str]] | None = None, runner_labels: list[str] | None = None,
               require_self_hosted: bool = False) -> Report:
    """All requirements for ``owner/repo``. ``mapping`` overrides the secret and variable names; without it the caller on the default
    branch (or ``local_caller``) says which names to look for, and the workflow's own names are the fallback."""
    ctx = _Context(client, repo, dict(CONVENTIONS["dark-factory"]))
    ctx.load()
    default = _check_default_branch(ctx)
    actions_check = _check_actions_enabled(ctx)
    caller, text = _check_caller(ctx, workflow, local_caller)
    if mapping is None and text:
        ctx.mapping.update(actions.secret_mapping(text))
    elif mapping:
        ctx.mapping.update(mapping)
    early = _load_installation(ctx)
    checks = [default, actions_check, _check_sha_pinning(ctx, text), caller, _check_rulesets(ctx), _check_classic(ctx), _check_app_installed(ctx, early),
              _check_app_permissions(ctx), _credential(ctx, "app-id", "DARK_FACTORY_APP_ID"),
              _credential(ctx, "app-private-key", "DARK_FACTORY_APP_PRIVATE_KEY"), _credential(ctx, "codex-key", "CODEX_API_KEY"),
              _check_runner(ctx, runner_labels or [], require_self_hosted)]
    return Report(repo, repo, ctx.default_branch, checks)


# -- command line ----------------------------------------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m darkfactory adopt", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="write the caller workflow, issue template, routing policy and README into a checkout")
    i.add_argument("target", help="the checkout directory of the adopting repository (must exist)")
    i.add_argument("--board", type=int, help="project number of the board")
    i.add_argument("--board-owner", help="organisation or user that owns the board (default: the owner of --repo)")
    i.add_argument("--tracking-issue", type=int, help="issue number in the target repository that receives the board status and Blocked comments")
    i.add_argument("--darkfactory-ref", default=None, help="full 40-character commit SHA of DarkFactory to pin the reusable workflow at "
                   "(default: the SHA the shipped caller template is pinned at)")
    i.add_argument("--allow-unpinned", action="store_true",
                   help="accept a branch or tag for --darkfactory-ref; organisations that require SHA pinning refuse such a caller")
    i.add_argument("--darkfactory-repo", default=DEFAULT_DARKFACTORY_REPO)
    i.add_argument("--repo", help="OWNER/REPO of the target, used for wording and the default board owner")
    i.add_argument("--runner-labels", help="preferred self-hosted labels, comma separated; default none (GitHub-hosted only)")
    i.add_argument("--secret-convention", default="dark-factory", choices=sorted(CONVENTIONS),
                   help="dark-factory: the workflow's own names; guiced-agent: variable GUICED_AGENT_APP_ID and secret GUICED_AGENT_APP_PRIVATE_KEY")
    i.add_argument("--secret-map", action="append", default=[], metavar="NAME=secrets.X|vars.X",
                   help="map one workflow input to a differently named secret or variable (repeatable)")
    i.add_argument("--force", action="store_true", help="overwrite files that were edited since init wrote them")
    i.add_argument("--dry-run", action="store_true", help="print what would happen and write nothing")
    c = sub.add_parser("check", help="read-only adoption check of a repository")
    c.add_argument("target", help="OWNER/REPO, or a local checkout directory (then pass --repo)")
    c.add_argument("--repo", help="OWNER/REPO when the target is a directory")
    c.add_argument("--workflow", default=CALLER_PATH, help=f"path of the caller workflow (default {CALLER_PATH})")
    c.add_argument("--secret-map", action="append", default=[], metavar="NAME=secrets.X|vars.X",
                   help="names to look for instead of the ones the caller maps (repeatable)")
    c.add_argument("--secret-convention", choices=sorted(CONVENTIONS), help="look for the names of a convention")
    c.add_argument("--runner-labels", help="self-hosted labels to look for, comma separated")
    c.add_argument("--require-self-hosted", action="store_true", help="FAIL unless an online self-hosted runner carries the labels")
    c.add_argument("--json", action="store_true", help="print the report as JSON")
    return ap


def _init_command(args, out: Callable[[str], None]) -> int:
    if args.repo and not _REPO.match(args.repo):
        raise AdoptError(f"--repo {args.repo!r} is not OWNER/REPO")
    ref = args.darkfactory_ref if args.darkfactory_ref is not None else default_darkfactory_ref()
    if not _REF.match(ref):
        raise AdoptError(f"--darkfactory-ref {ref!r} is not a plain branch, tag or commit name")
    if not _FULL_SHA.match(ref) and not args.allow_unpinned:
        raise AdoptError(f"--darkfactory-ref {ref!r} is not a full 40-character commit SHA: init writes only SHA-pinned references. "
                         "Pass the SHA, or --allow-unpinned to accept a branch or tag (organisations that require SHA pinning refuse it)")
    if not _REPO.match(args.darkfactory_repo):
        raise AdoptError(f"--darkfactory-repo {args.darkfactory_repo!r} is not OWNER/REPO")
    if args.board_owner and not re.match(r"^[A-Za-z0-9][A-Za-z0-9-]*$", args.board_owner):
        raise AdoptError(f"--board-owner {args.board_owner!r} is not a GitHub login")
    labels = [x.strip() for x in (args.runner_labels or "").split(",") if x.strip()]
    if any(not _LABEL.match(x) or "'" in x for x in labels):
        raise AdoptError("--runner-labels may contain letters, digits and . : / + @ - _ only")
    for n, v in (("--board", args.board), ("--tracking-issue", args.tracking_issue)):
        if v is not None and v < 1:
            raise AdoptError(f"{n} must be a positive number")
    opts = InitOptions(args.board, args.board_owner, args.tracking_issue, ref, args.darkfactory_repo, args.repo,
                       tuple(labels), parse_secret_map(args.secret_map, args.secret_convention), args.allow_unpinned)
    results = init(args.target, opts, force=args.force, dry_run=args.dry_run)
    verb = {"created": "would create", "unchanged": "unchanged", "updated": "would update", "overwritten": "would overwrite",
            "skipped": "would skip"} if args.dry_run else None
    for r in results:
        out(f"{(verb or {}).get(r.status, r.status):<16}{r.path}" + (f"  ({r.detail})" if r.detail else ""))
    counts = {s: sum(1 for r in results if r.status == s) for s in ("created", "updated", "overwritten", "unchanged", "skipped")}
    changed = any(counts[s] for s in ("created", "updated", "overwritten"))
    out(("Dry run, nothing written. " if args.dry_run else "") + ", ".join(f"{n} {s}" for s, n in counts.items() if n)
        + ("" if changed else "; nothing changed"))
    for w in opts.warnings():
        out(f"warning: {w}")
    out(f"Next (protected, maintainer): see {DOCS_URL}; check progress with `python -m darkfactory adopt check OWNER/REPO`.")
    return 0


def _check_command(args, out: Callable[[str], None], client: Client | None = None) -> int:
    target = args.target
    path = Path(target)
    repo = args.repo
    local_text = None
    if path.is_dir():
        caller = path / args.workflow
        local_text = caller.read_text(encoding="utf-8") if caller.is_file() else None
    elif repo is None:
        repo = target
    if repo is None or not _REPO.match(repo):
        raise AdoptError("the target is a directory without --repo OWNER/REPO, or the repository is not OWNER/REPO: the API checks need OWNER/REPO")
    mapping = None
    if args.secret_map or args.secret_convention:
        mapping = parse_secret_map(args.secret_map, args.secret_convention or "dark-factory")
    labels = [x.strip() for x in (args.runner_labels or "").split(",") if x.strip()]
    report = run_checks(client or GhClient(), repo, workflow=args.workflow, local_caller=local_text, mapping=mapping,
                        runner_labels=labels, require_self_hosted=args.require_self_hosted)
    report.target = target
    out(json.dumps(report.as_dict(), indent=2) if args.json else report.render())
    return report.exit_code


def main(argv: list[str] | None = None, out: Callable[[str], None] = print, client: Client | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = _build_parser().parse_args(argv)
    try:
        return _init_command(args, out) if args.cmd == "init" else _check_command(args, out, client)
    except AdoptError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

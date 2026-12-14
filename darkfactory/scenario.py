"""The scenario-author role of the orchestrator (DarkFactory#7). See docs/orchestrate.md.

Before an issue is dispatched to its implementer it needs a scenario (``factory/scenarios/<issue-repo>-<number>/``
committed in the owning repository, announced by a ``Scenario:`` comment) or a recorded skip. When it has neither,
the orchestrator runs a scenario-author subagent first, through the same :class:`~darkfactory.executor.Executor`,
with the brief built here from docs/DARK-FACTORY-SCENARIOS.md and its template in DevelopmentSuite. The author
starts before any implementer run exists, so it can never see an implementer's branch, commits or diff, and it does
not change the board status.

This module holds the pure parts: where a scenario lives, reading what an author left on the issue, the author's
markers, the author's brief and request, the judgement of a finished run, and a fake executor for tests and
``--snapshot`` rehearsals. The orchestrator (``darkfactory/orchestrate.py``) owns the board writes, the events and
the decision to dispatch the implementer.

Python 3.11+, standard library only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from darkfactory.executor import FakeExecutor, RunRequest, RunResult

ROLE = "scenario-author"
ROLE_ENV = "DARKFACTORY_ROLE"            # set in RunRequest.env of an author run; absent means the implementer
SCENARIO_DIR_ENV = "DARKFACTORY_SCENARIO_DIR"
DEFAULT_ATTEMPTS = 2                      # author runs per issue before the operator has to step in
# Executors name their log files <repo>-<number>-a<attempt>. An author run uses attempt numbers from here up so that
# its brief and output logs never overwrite those of the implementer's attempt 1, 2, ...
AUTHOR_ATTEMPT_OFFSET = 1000

# The line the orchestrator already reads: a scenario location or a skip. Anything after "Scenario:" on that line.
SCENARIO_RE = re.compile(r"^\s*Scenario:\s*(factory/scenarios/\S+.*|skipped\b.*)$", re.I | re.M)
_SKIP_HEAD = re.compile(r"^\s*Scenario:\s*skipped\b", re.I)
_SKIP_RULE = re.compile(r"^\s*Rule:\s*(documentation-only|evidence-only)\b", re.I | re.M)
_SKIP_REASON = re.compile(r"^\s*Reason:\s*\S", re.I | re.M)
_AT_SHA = re.compile(r"\bat\s+(?:commit\s+)?`?([0-9a-f]{7,40})\b", re.I)
_AUTHOR_MARKER = re.compile(r"<!--\s*dark-factory:scenario-author\b([^>]*?)-->")
_ATTR = re.compile(r"(\w+)=(\S+)")


# ------------------------------------------------------------------------------------------------ location

def issue_repo(repo: str) -> str:
    """The repository name of ``owner/repo``: the ``<issue-repo>`` of the scenario directory."""
    return repo.rsplit("/", 1)[-1]


def scenario_dir(repo: str, number: int) -> str:
    """``factory/scenarios/<issue-repo>-<number>/``, the only place the author writes (with a trailing slash)."""
    return f"factory/scenarios/{issue_repo(repo)}-{number}/"


def author_paths(repo: str, number: int, test_paths: list[str] = ()) -> list[str]:
    """What the author may create or edit: its scenario directory and any test file the plan lets it commit."""
    return [scenario_dir(repo, number) + "**", *test_paths]


def commit_message(repo: str, number: int) -> str:
    """The message of a scenario commit, as the author brief gives it."""
    return f"Scenario for {issue_repo(repo)}#{number}"


def format_scenario_comment(repo: str, number: int, sha: str, base_sha: str, files: list[str] = ()) -> str:
    """The ``Scenario:`` comment the orchestrator posts when the executor committed and pushed the author's files and the
    author left none. Its first line has the form the author is told to use, so :func:`inspect_record` reads it."""
    listed = "".join(f"\n- `{f}`" for f in files)
    return (f"Scenario: {scenario_dir(repo, number)} at {sha} (base {base_sha})\n\n"
            "Posted by the Dark Factory orchestrator: the scenario author's sandbox keeps `.git` read-only, so the executor "
            "committed the author's files outside the sandbox, pushed them without force and verified the commit on the "
            f"default branch. The base-revision result and the gaps are in `{scenario_dir(repo, number)}scenario.md`."
            + (f"\n\nFiles committed:{listed}" if listed else ""))


def delivered_sha(result: RunResult) -> str | None:
    """The commit an executor pushed for this run (``details["delivery"]``), or None."""
    d = result.details.get("delivery") if isinstance(result.details, dict) else None
    return d.get("head_sha") if isinstance(d, dict) and d.get("status") == "pushed" and d.get("head_sha") else None


# ------------------------------------------------------------------------------------- reading the issue

def scenario_lines(comments: list[str]) -> list[str]:
    """Every ``Scenario:`` value (a location or a skip) in the comments, in order."""
    # Failed author reports quote arbitrary executor output, including the brief's
    # example Scenario line. Keep these comments for attempt accounting only.
    return [m.group(1).strip() for text in comments
            if not re.match(r"^\s*<!-- dark-factory:scenario-author [^>]* state=finished outcome=failed -->", text)
            for m in SCENARIO_RE.finditer(text)]


def find_scenario(comments: list[str]) -> str | None:
    """The latest ``Scenario:`` value, or None: what the orchestrator treats as "the issue has a scenario or a skip"."""
    found = scenario_lines(comments)
    return found[-1] if found else None


def names_expected_dir(line: str, repo: str, number: int) -> bool:
    """True when a scenario location line points at this issue's directory (a skip line has no location)."""
    return bool(re.match(rf"{re.escape(scenario_dir(repo, number).rstrip('/'))}(?:/|\s|$)", line))


@dataclass
class Recorded:
    """What a scenario author (or anyone) left on the issue."""
    kind: str | None = None                 # "scenario" | "skip" | None
    line: str = ""
    sha: str = ""                           # the scenario commit named by a Scenario comment
    rule: str = ""                          # documentation-only | evidence-only, for a skip
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.kind is not None and not self.problems


def inspect_record(comments: list[str], repo: str, number: int) -> Recorded:
    """Classify the latest ``Scenario:`` comment and check that it has the form the templates give it.

    A scenario comment must name this issue's directory and a commit (``at <sha>``). A skip comment must name one
    of the two skip rules and give a reason (docs/templates/dark-factory-scenario.md, form 2)."""
    text = "\n".join(comments)
    matches = list(SCENARIO_RE.finditer(text))
    if not matches:
        return Recorded()
    m = matches[-1]
    line = m.group(1).strip()
    if _SKIP_HEAD.match("Scenario: " + line):
        rec = Recorded("skip", line)
        block = "\n".join(text[m.start():].splitlines()[:40])
        rule = _SKIP_RULE.search(block)
        rec.rule = rule.group(1).lower() if rule else ""
        if not rule:
            rec.problems.append("the skip comment names no `Rule:` of documentation-only or evidence-only")
        if not _SKIP_REASON.search(block):
            rec.problems.append("the skip comment gives no `Reason:`")
        return rec
    rec = Recorded("scenario", line)
    if not names_expected_dir(line, repo, number):
        rec.problems.append(f"the Scenario comment names `{line.split()[0]}`, not `{scenario_dir(repo, number)}`")
    sha = _AT_SHA.search(line)
    if sha:
        rec.sha = sha.group(1)
    else:
        rec.problems.append("the Scenario comment names no commit (`at <sha>`)")
    return rec


# ------------------------------------------------------------------------------------------------ markers

def format_author_marker(key: str, attempt: int, state: str, outcome: str | None = None) -> str:
    extra = f" outcome={outcome}" if outcome else ""
    return f"<!-- dark-factory:scenario-author issue={key} attempt={attempt} state={state}{extra} -->"


@dataclass(frozen=True)
class AuthorHistory:
    started: int = 0
    finished: tuple[str, ...] = ()           # outcomes of finished runs, in order

    @property
    def attempt(self) -> int:
        return self.started

    @property
    def interrupted(self) -> bool:
        return self.started > len(self.finished)


def author_history(comments: list[str], key: str) -> AuthorHistory:
    """Author run markers of ``key`` in the comments. Other issues' and malformed markers are ignored."""
    started, finished = 0, []
    for text in comments:
        for m in _AUTHOR_MARKER.finditer(text):
            a = dict(_ATTR.findall(m.group(1)))
            if a.get("issue") != key or not a.get("attempt", "").isdigit():
                continue
            if a.get("state") == "started":
                started = max(started, int(a["attempt"]))
            elif a.get("state") == "finished":
                finished.append(a.get("outcome", ""))
    return AuthorHistory(started, tuple(finished))


def author_blockers(key: str, comments: list[str], implementer_runs: bool, attempts: int) -> list[str]:
    """Reasons the author may NOT be run for an issue that has neither a scenario nor a skip. Empty: it may run."""
    out: list[str] = []
    if implementer_runs:
        out.append("no scenario and no skip, and an implementer run is already recorded on the issue: the scenario "
                   "author must start before any implementer so that it cannot see its work, so none is run now "
                   "(record a `Scenario:` or skip comment by hand, or set the plan's `scenario`)")
    h = author_history(comments, key)
    if h.started >= attempts:
        out.append(f"no scenario and no skip: the scenario author has already run {h.started} time(s) "
                   f"(limit {attempts}) without leaving one; record a `Scenario:` or skip comment by hand, or raise "
                   "--scenario-author-attempts")
    return out


# ------------------------------------------------------------------------------------------------ the brief

_SCENARIO_FORM = """\
    # Scenario for {repo}#{n}

    - Issue: {url}
    - Author: <you, as a subagent>
    - Base revision: {base}
    - Issue body read: <UTC date and time>

    | # | Acceptance item (verbatim) | Command or inspection | Success observation | Negative observation |
    | --- | --- | --- | --- | --- |
    | S1 | <acceptance item copied exactly> | <exact command with its working directory, or the file to inspect> | <what is seen when it passes> | <what is seen when it must fail, or "none applicable"> |

    ## Fixtures
    <None. Or each fixture under `fixtures/`, what it holds and what produced it. Name any test file you commit
    outside the scenario directory.>

    ## Result at the base revision
    <the command run at {base} and the actual result; for new behaviour a pass here is a defect in the scenario>

    ## Gaps
    <acceptance items with no row, cases the scenario cannot check, or "None">"""

_SKIP_FORM = """\
    Scenario: skipped.
    Rule: <documentation-only | evidence-only>
    Reason: <why the rule applies; state that no code, build file, test, workflow, script or generated output is touched>
    Acceptance items checked directly at verification:
    - <item 1, with the command or inspection, for example `test -f docs/X.md` and `grep -n "## Heading" docs/X.md`>
    - <item 2>
    Recorded by: <you> at <UTC date and time>. The maintainer may override by comment."""


def render_author_brief(*, repo: str, number: int, title: str, project: int, owner: str, attempt: int,
                        base_sha: str, branch: str, clone_url: str, workdir: str, push_mode: str, push_checked: str,
                        push_authorisation: str | None, agents_md: str, skills: str, prerequisites: str,
                        co_author: str, maintainer_checkout: str | None, clone_root_note: str,
                        extra_paths: list[str] = (), read_first: str | None = None, resume_note: str = "",
                        executor_delivery: bool = False) -> str:
    """The scenario-author brief: the subagent brief template with the author's role, deliverables and delivery rules.

    It contains the issue, the owning repository at its base revision and the scenario location. It never contains
    an implementer's allowed paths, plan, context, branch or diff: none of that exists when the author starts.

    ``executor_delivery`` renders the variant for an author that cannot write ``.git`` (Codex ``workspace-write``,
    DarkFactory#19): it leaves the files uncommitted and the executor commits and pushes them; the orchestrator then posts
    the ``Scenario:`` comment itself when the author did not."""
    name = f"{issue_repo(repo)}-{number}"
    sdir = scenario_dir(repo, number)
    url = f"https://github.com/{repo}/issues/{number}"
    mode_line = f"- Push mode (guardrails table, checked {push_checked}): {push_mode}."
    if push_mode == "PR required (operator bypass)":
        mode_line += f"\n  Direct push is authorised for this issue: {push_authorisation}"
    read_first = read_first or (f"`gh issue view {number} --repo {repo} --comments`. Its Outcome, Scope\n"
                                f"and Acceptance sections are your specification. URL: {url}")
    maint = maintainer_checkout or "any existing checkout of this repository"
    deliverables = "\n".join(f"{i}. `{p}`: {what}." for i, (p, what) in enumerate(
        [(sdir + "scenario.md", "the scenario, in the form below"),
         (sdir + "fixtures/", "inputs, expected-output files and scripts, only when a row needs them"),
         *[(p, "a check that must live in the build's test tree; name it in scenario.md") for p in extra_paths]], 1))
    form = _SCENARIO_FORM.format(repo=repo, n=number, url=url, base=base_sha)
    context = (f"Orchestrated scenario-author run, attempt {attempt}, on project {project}. Prerequisites: {prerequisites}. "
               "No implementer has started on this issue: it is Ready and carries no run marker. You are not the "
               "implementer and you do not implement anything.")
    if resume_note:
        context += " " + resume_note
    if executor_delivery:
        finish = ("Leave the finished scenario files uncommitted in the clone (the executor commits them after you exit; "
                  "do not run git commit or git push).")
        push_rejected = ""
        delivery_rules = f"""DELIVERY RULES
- You do not change the board: no status, no run marker. The orchestrator started no implementer and starts one only
  after it reads the Scenario or skip comment.
- Do NOT run `git add`, `git commit`, `git pull`, `git push` or any other command that writes to `.git`: the sandbox of this
  run keeps `.git` read-only, so they fail. Leave the scenario files as uncommitted changes in the working tree of the
  clone. Run your checks and use `gh` as usual.
- After you exit, the executor (outside the sandbox) lists the changed and untracked files and refuses the whole delivery,
  naming the file, if any is outside the paths above. Otherwise it commits exactly those files with the message
  `Scenario for {issue_repo(repo)}#{number}`, ending with the line `Co-Authored-By: {co_author}`, runs
  `git pull --rebase origin {branch}`, pushes with `git push origin HEAD:{branch}` (never forced) and verifies the commit
  on origin/{branch}.
- The scenario commit does not exist yet while you work, so do not post a `Scenario:` comment for a scenario and do not
  invent a SHA: the orchestrator posts `Scenario: {sdir} at <SHA> (base {base_sha})` itself after the executor has pushed.
  Put the base-revision result and the gaps in `{sdir}scenario.md`.
- A skip (form 2) is different: change no file, post the skip comment yourself (`gh issue comment {number}
  --repo {repo} --body-file <file>`) and stop.
- If you cannot finish, or a protected action is needed, STOP: do not work around it and do not record a Scenario or skip
  comment. Comment what you attempted and what is needed, and report.
- Never publish, release, tag, deploy, delete, change repository or organisation settings, or read
  secrets or the keys folder."""
        final_report = f"""FINAL REPORT (brief, this form only)
Issue: {repo}#{number}
Role: scenario author, attempt {attempt}
Result: scenario (files ready for the executor to commit) | skipped | stopped
Scenario: {sdir} (committed by the executor after you exit), or the skip rule, or none
Base revision result: <what happened when the scenario ran at {base_sha}>
Acceptance items: <rows>/<total> covered; gaps: <items or none>
Comment: <URL of the skip comment, or none>
Blocked or surprising: <one or two lines, or none>"""
    else:
        finish = f"Finish with `git status` clean and `git log origin/{branch}..HEAD` empty."
        push_rejected = "If a push is rejected, leave the clone in place and name its path and the unpushed commit in your comment.\n"
        delivery_rules = f"""DELIVERY RULES
- You do not change the board: no status, no run marker. The orchestrator started no implementer and starts one only
  after it reads your Scenario or skip comment.
- Commit only the paths above, with the message `Scenario for {issue_repo(repo)}#{number}`, ending with the line
  `Co-Authored-By: {co_author}`.
- Then `git pull --rebase origin {branch}` and `git push origin HEAD:{branch}`. Never force-push. No pull request.
  If a push races another agent, rebase and retry.
- After the push, verify the commit on origin/{branch}. Then post ONE issue comment (`gh issue comment {number}
  --repo {repo} --body-file <file>`) whose first line is exactly:
    Scenario: {sdir} at <full scenario commit SHA> (base {base_sha})
  followed by the base-revision result and the gaps. A skip comment (form 2) replaces it when a skip rule applies.
- If the push is rejected, or a protected action is needed, STOP: do not work around it and do not record a
  Scenario or skip comment. Comment what you attempted, the exact rejection and what is needed, and report.
- Never publish, release, tag, deploy, delete, change repository or organisation settings, or read
  secrets or the keys folder."""
        final_report = f"""FINAL REPORT (brief, this form only)
Issue: {repo}#{number}
Role: scenario author, attempt {attempt}
Result: scenario | skipped | stopped
Scenario: {sdir} at <full SHA> on {repo} {branch}, or the skip rule, or none
Base revision result: <what happened when the scenario ran at {base_sha}>
Acceptance items: <rows>/<total> covered; gaps: <items or none>
Comment: <URL of the Scenario or skip comment>
Blocked or surprising: <one or two lines, or none>"""
    return f"""You are a factory scenario author preparing GitHub issue {repo}#{number} ("{title}") for its implementer.
Read it first: {read_first}
It is an item on org project {project}.

ROLE (docs/DARK-FACTORY-SCENARIOS.md in GuicedEE/DevelopmentSuite)
- You turn the issue's acceptance items into a runnable scenario BEFORE any implementation exists, or you record
  a skip. The party that checks the work must not be the party that does it.
- Work from the issue (Outcome, Scope, Acceptance, its native prerequisites), the repository's AGENTS.md and the
  repository at the base revision below. Nothing else. No implementer has run, so there is no branch, plan, commit or
  diff of one to read; do not look for any, and do not read other branches or other issues' work.
- Each scenario row quotes one acceptance item verbatim. A row that covers no acceptance item is not added. An
  acceptance item with no row is listed under Gaps.
- Run the scenario once against the base revision and record the actual result in it. For new behaviour that result
  is expected to be a failure; a scenario that passes at the base proves nothing and is said so. If it cannot be run
  there, say why under Gaps.

CONTEXT
{context}

REPOSITORY
- Owning repository: {repo}, default branch {branch}, base revision {base_sha}.
{mode_line}
- AGENTS.md: {agents_md}.
- Selected skills: {skills}.
- Scenario: none exists yet; writing it (or recording a skip) is this run's task. Location: `{sdir}`.

ISOLATION
Work only in the isolated clone at {workdir}. Do not touch {maint}, which may have unrelated
uncommitted changes. {finish} {clone_root_note}
{push_rejected}
DELIVERABLES (the only paths you may create or edit)
{deliverables}
Do not touch any other file. Never edit anything the implementer will own; you have no knowledge of it.

SCENARIO FORM (docs/templates/dark-factory-scenario.md, form 1), written to `{sdir}scenario.md`
{form}

SKIP FORM (form 2): allowed only when every acceptance item is met by a file existing with stated content and
nothing else changes (documentation-only), or the deliverable is an observation recorded on the issue and the
repository needs no change (evidence-only). Never skip a change to code, tests, build files, workflows, scripts or
generated output, an item with a negative case, or an item whose result depends on running the change. Post it as an
issue comment and push nothing:
{_SKIP_FORM}

CONCURRENT BRIEFS
None. Your path is this issue's own scenario directory.

{delivery_rules}

{final_report}
"""


@dataclass
class AuthorRun:
    """One prepared scenario-author run: the request for the executor and what the judgement needs."""
    key: str
    attempt: int                  # author run number on this issue (1, 2, ...)
    base_sha: str
    branch: str
    clone_url: str
    request: RunRequest

    @property
    def scenario_dir(self) -> str:
        return self.request.env[SCENARIO_DIR_ENV]


def make_request(*, key: str, repo: str, number: int, title: str, attempt: int, brief: str, workdir: str, clone_url: str,
                 branch: str, base_sha: str, project: int, owner: str, extra_paths: list[str] = (),
                 executor_brief: str = "", co_author: str = "") -> AuthorRun:
    """The :class:`RunRequest` of an author run. The role travels in ``env`` (``DARKFACTORY_ROLE=scenario-author``);
    the allowed paths are the issue's scenario directory (and the plan's test paths) and nothing else."""
    req = RunRequest(key=key, repo=repo, number=number, title=title, attempt=AUTHOR_ATTEMPT_OFFSET + attempt, brief=brief,
                     workdir=workdir, clone_url=clone_url, default_branch=branch, base_sha=base_sha, project=project,
                     owner=owner, allowed_paths=author_paths(repo, number, list(extra_paths)), read_only_paths=[],
                     env={ROLE_ENV: ROLE, SCENARIO_DIR_ENV: scenario_dir(repo, number)}, executor_brief=executor_brief,
                     commit_message=commit_message(repo, number), co_author=co_author)
    return AuthorRun(key, attempt, base_sha, branch, clone_url, req)


# --------------------------------------------------------------------------------------------- judgement

@dataclass
class AuthorVerdict:
    outcome: str                  # scenario | skip | failed
    reason: str = ""              # why it failed, or a note on a success whose run ended badly
    record: Recorded = field(default_factory=Recorded)


def run_note(result: RunResult) -> str:
    if result.error:
        return result.error
    if result.timed_out:
        return f"the run timed out after {result.elapsed_s:.0f}s"
    if not result.ok:
        return f"the run exited with code {result.exit_code}"
    return ""


def judge(run: AuthorRun, repo: str, number: int, comments: list[str], result: RunResult, tip_after: str | None,
          tip_error: str = "") -> AuthorVerdict:
    """Decide from the issue (and the default branch tip) whether the author left a scenario or a skip.

    The board decides, not the exit code, as for implementers: a valid record from a run that then exited badly is
    accepted with the exit noted. A Scenario comment whose commit never reached the remote (the default branch is
    still at the author's base) is not a scenario."""
    rec = inspect_record(comments, repo, number)
    note = run_note(result)
    if rec.kind is None:
        why = note or "the run exited 0"
        return AuthorVerdict("failed", f"{why} and left neither a `Scenario:` comment nor a skip comment", rec)
    if rec.problems:
        return AuthorVerdict("failed", "; ".join(rec.problems) + (f" ({note})" if note else ""), rec)
    if rec.kind == "scenario":
        if tip_after is None:
            return AuthorVerdict("failed", f"the default branch could not be read after the run: {tip_error}", rec)
        if tip_after == run.base_sha:
            return AuthorVerdict("failed", f"the Scenario comment names commit {rec.sha} but nothing was pushed: "
                                           f"the default branch is still at the base revision {run.base_sha}", rec)
    return AuthorVerdict(rec.kind, f"the run ended badly ({note}) after recording it" if note else "", rec)


def failure_comment(key: str, number: int, attempt: int, v: AuthorVerdict, run: AuthorRun, result: RunResult) -> str:
    kept = f" The clone was kept at {result.clone_kept}." if result.clone_kept else ""
    tail = f"\n\nLast output:\n```\n{result.output[-1200:]}\n```" if result.output else ""
    return (f"{format_author_marker(key, attempt, 'finished', 'failed')}\n"
            f"## Scenario author stopped on #{number}\n\n"
            f"**Attempted:** the orchestrator ran a scenario author (attempt {attempt}, base `{run.base_sha}`) because the "
            f"issue had neither a scenario nor a recorded skip.\n"
            f"**Stopped by:** {v.reason}.{tail}\n"
            f"**Needed:** the maintainer inspects the issue and `{scenario_dir(run.request.repo, number)}`, then records a "
            f"`Scenario:` or skip comment by hand, or lets the author run again. No implementer was started; the issue "
            f"stays Ready and is held.{kept}")


# --------------------------------------------------------------------------------------- fake executor

class FakeScenarioExecutor(FakeExecutor):
    """:class:`FakeExecutor` that also plays the scenario author, for tests and ``--snapshot`` rehearsals.

    A request whose ``env`` carries ``DARKFACTORY_ROLE=scenario-author`` is handled by ``author_script`` (a behaviour or
    a list of behaviours per issue key, default ``author_default``); every other request behaves as in
    :class:`FakeExecutor`. Author behaviours: ``"scenario"`` post the Scenario comment and call ``on_push`` (a scenario
    commit reached the remote), ``"skip"`` post the documentation-only skip comment, ``"claim"`` post the Scenario
    comment without pushing, ``"nothing"`` exit 0 and leave nothing, ``"fail"`` exit 1, ``"raise"`` raise, or a callable
    ``f(request, executor) -> RunResult | None``. ``authors`` lists the author requests in order."""

    def __init__(self, ops, script: dict | None = None, *, author_script: dict | None = None,
                 author_default: str = "scenario", on_push=lambda req: None, **kw):
        super().__init__(ops, script, **kw)
        self.author_script, self.author_default, self.on_push = dict(author_script or {}), author_default, on_push
        self.authors: list[RunRequest] = []

    def _behaviour(self, req: RunRequest):
        if req.env.get(ROLE_ENV) != ROLE:
            return super()._behaviour(req)
        self.authors.append(req)
        b = self.author_script.get(req.key, self.author_default)
        if isinstance(b, list):
            b = b[min(len(self.authors_of(req.key)), len(b)) - 1]
        return b if callable(b) else (lambda r, ex, _b=b: self.play_author(_b, r))

    def authors_of(self, key: str) -> list[RunRequest]:
        return [r for r in self.authors if r.key == key]

    def play_author(self, behaviour: str, req: RunRequest) -> RunResult:
        sdir = req.env[SCENARIO_DIR_ENV]
        if behaviour in ("scenario", "claim"):
            self.ops.comment(req.repo, req.number,
                             f"Scenario: {sdir} at {'ab' * 20} (base {req.base_sha})\n\nBase-revision result: S1 fails.")
            if behaviour == "scenario":
                self.on_push(req)
            return RunResult(ok=True, exit_code=0, output="Result: scenario")
        if behaviour == "skip":
            self.ops.comment(req.repo, req.number,
                             "Scenario: skipped.\nRule: documentation-only\nReason: every acceptance item is met by a file "
                             "with stated content; no code, build file, test, workflow, script or generated output is "
                             "touched.\nAcceptance items checked directly at verification:\n- `test -f docs/X.md`\n"
                             "Recorded by: fake author at 2026-12-10T12:00:00Z. The maintainer may override by comment.")
            return RunResult(ok=True, exit_code=0, output="Result: skipped")
        if behaviour == "nothing":
            return RunResult(ok=True, exit_code=0, output="Result: stopped")
        if behaviour == "fail":
            return RunResult(ok=False, exit_code=1, output="the author crashed")
        if behaviour == "raise":
            raise RuntimeError("fake author failure")
        raise ValueError(f"unknown fake author behaviour {behaviour!r}")


def rehearsal_executor(memory, advance) -> FakeScenarioExecutor:
    """The executor of ``--snapshot`` rehearsals: implementers as in ``FakeExecutor``, authors that "push"."""
    return FakeScenarioExecutor(memory, on_push=lambda req: advance())


__all__ = ["ROLE", "ROLE_ENV", "SCENARIO_RE", "DEFAULT_ATTEMPTS", "AUTHOR_ATTEMPT_OFFSET", "AuthorRun", "AuthorVerdict",
           "FakeScenarioExecutor", "Recorded", "author_blockers", "author_history", "author_paths", "failure_comment",
           "find_scenario", "format_author_marker", "format_scenario_comment", "delivered_sha", "commit_message", "inspect_record", "issue_repo", "judge", "make_request",
           "names_expected_dir", "render_author_brief", "scenario_dir", "scenario_lines"]

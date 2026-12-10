"""Choose the runner for the reusable workflow: self-hosted first, GitHub-hosted as the fallback (DarkFactory#14).

``decide`` turns the preferred runner labels, a mode and an injectable API lookup into the ``runs-on`` labels:

* ``auto``: the labels when an **online** self-hosted runner that carries all of them exists, else ``["ubuntu-latest"]``.
  When the runner list cannot be read (403, no token, any error) the labels are used only with ``assume_online``;
  otherwise it falls back to hosted and says why.
* ``self-hosted``: always the labels (``["self-hosted"]`` when none are configured). It never falls back; when no online
  runner is found the decision carries a warning, and the job waits in GitHub's queue for a runner.
* ``hosted``: always ``["ubuntu-latest"]``, and the API is not asked.

Runners are listed at repository scope (``GET /repos/{owner}/{repo}/actions/runners``) and organisation scope
(``GET /orgs/{owner}/actions/runners``), page by page. A runner matches when ``status`` is ``online`` and its labels
(case-insensitively) include every wanted label. A **busy** runner still counts as available: the job queues behind the
current one, and one board is driven by one run at a time anyway (docs/actions.md).

The same module reads where a run actually executes (:func:`runner_from_env`) so the orchestrator can put the runner kind,
labels, operating system and architecture in the run marker and in the events the ledger reads.

No secret is read or printed: the API token is whatever ``gh`` finds in ``GH_TOKEN`` and only its presence is tested here.
Python 3.11+, standard library only.

Command line (the ``choose-runner`` job)::

    python -m darkfactory.runners choose     reads DF_RUNNER_MODE, DF_RUNNER_LABELS_INPUT, DF_RUNNER_LABELS_VAR,
                                             DF_ASSUME_ONLINE, DF_REPOSITORY and GH_TOKEN; writes runs-on, kind, labels,
                                             reason and lookup to GITHUB_OUTPUT. Exit 0, or 2 for a bad forced configuration.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Mapping

MODES = ("auto", "self-hosted", "hosted")
HOSTED_LABELS = ("ubuntu-latest",)
SELF_HOSTED_LABEL = "self-hosted"
LABELS_VARIABLE = "DARK_FACTORY_RUNNER_LABELS"
PER_PAGE = 100
MAX_PAGES = 50
KIND_SELF_HOSTED = "self-hosted"
KIND_HOSTED = "github-hosted"

_TOKEN = re.compile(r"[^\w.:/+@-]")


class LookupUnavailable(Exception):
    """The runner list could not be read. ``status`` is the HTTP status when there was one (403 without permission)."""

    def __init__(self, scope: str, status: int | None, message: str = ""):
        super().__init__(f"{scope}: " + (f"HTTP {status}" if status else "no answer") + (f" ({message})" if message else ""))
        self.scope, self.status = scope, status


# A lookup takes an API path with its query string and returns the parsed JSON object, or raises LookupUnavailable.
Lookup = Callable[[str], dict]


def gh_lookup(path: str, run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run) -> dict:
    """The real lookup: ``gh api PATH``. Only the HTTP status of a failure is kept, never the response or any credential."""
    scope = path.split("?", 1)[0]
    try:
        r = run(["gh", "api", path], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LookupUnavailable(scope, None, type(exc).__name__) from exc
    if r.returncode:
        m = re.search(r"HTTP (\d{3})", (r.stderr or "") + (r.stdout or ""))
        raise LookupUnavailable(scope, int(m.group(1)) if m else None)
    try:
        body = json.loads(r.stdout)
    except ValueError as exc:
        raise LookupUnavailable(scope, None, "not JSON") from exc
    if not isinstance(body, dict):
        raise LookupUnavailable(scope, None, "unexpected response")
    return body


def list_runners(lookup: Lookup, path: str) -> list[dict]:
    """Every runner at one scope, following the pages until the reported total (a short page when none is reported) or an empty page."""
    found: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        body = lookup(f"{path}?per_page={PER_PAGE}&page={page}")
        runners = body.get("runners")
        if not isinstance(runners, list):
            raise LookupUnavailable(path, None, "no runners list in the response")
        found += [r for r in runners if isinstance(r, dict)]
        total = body.get("total_count")
        if not runners:
            break
        if isinstance(total, int):
            if len(found) >= total:
                break
        elif len(runners) < PER_PAGE:
            break
    return found


def runner_label_names(runner: Mapping) -> set[str]:
    labels = runner.get("labels")
    names = set()
    if isinstance(labels, list):
        for x in labels:
            name = x.get("name") if isinstance(x, dict) else x
            if isinstance(name, str) and name.strip():
                names.add(name.strip().lower())
    return names


def matches(runner: Mapping, wanted: list[str]) -> bool:
    """Online, and every wanted label present (labels compare case-insensitively, as GitHub's do)."""
    return runner.get("status") == "online" and {w.lower() for w in wanted} <= runner_label_names(runner)


@dataclass(frozen=True)
class Found:
    matching: int            # online runners that carry every label (idle plus busy)
    busy: int
    errors: tuple[str, ...]  # scopes that could not be read, as short messages

    @property
    def idle(self) -> int:
        return self.matching - self.busy


def find_runners(lookup: Lookup, repository: str, wanted: list[str]) -> Found:
    """Online matching runners at repository and organisation scope, de-duplicated by runner id."""
    owner = repository.split("/", 1)[0] if "/" in repository else ""
    scopes = [f"/repos/{repository}/actions/runners"] if owner else []
    if owner:
        scopes.append(f"/orgs/{owner}/actions/runners")
    seen: dict[object, bool] = {}
    errors: list[str] = []
    for scope in scopes:
        try:
            runners = list_runners(lookup, scope)
        except LookupUnavailable as exc:
            errors.append(str(exc))
            continue
        for r in runners:
            if matches(r, wanted):
                seen.setdefault(r.get("id", (scope, len(seen))), r.get("busy") is True)
    if not scopes:
        errors.append("no repository given")
    return Found(len(seen), sum(1 for b in seen.values() if b), tuple(errors))


# -- labels ---------------------------------------------------------------------------------------------------------------

def parse_labels(raw: str | None) -> list[str]:
    """Labels from a JSON array (``["self-hosted","linux"]``) or a comma separated list. Blank is no labels.
    Raises ValueError for anything else; duplicates are dropped, order kept."""
    text = (raw or "").strip()
    if not text:
        return []
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValueError(f"runner labels are not valid JSON: {exc.msg}") from exc
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise ValueError("runner labels must be a JSON array of strings")
        items = data
    else:
        items = text.split(",")
    out: list[str] = []
    for x in (i.strip() for i in items):
        if x and x.lower() not in {o.lower() for o in out}:
            out.append(x)
    return out


def preferred_labels(input_value: str | None, variable_value: str | None) -> list[str]:
    """The input wins when it names labels; otherwise the ``DARK_FACTORY_RUNNER_LABELS`` variable; otherwise none."""
    return parse_labels(input_value) or parse_labels(variable_value)


def with_self_hosted(labels: list[str]) -> list[str]:
    """Every self-hosted runner carries the ``self-hosted`` label; add it when the caller left it out."""
    if not labels:
        return [SELF_HOSTED_LABEL]
    return labels if any(l.lower() == SELF_HOSTED_LABEL for l in labels) else [SELF_HOSTED_LABEL, *labels]


# -- the decision ----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Decision:
    runs_on: tuple[str, ...]
    kind: str                # self-hosted | github-hosted
    mode: str
    reason: str              # one line
    lookup: str              # ok | unavailable | skipped
    matching: int = 0
    busy: int = 0
    warning: str = ""        # something the maintainer should see even though the job goes ahead

    def outputs(self) -> dict[str, str]:
        return {"runs-on": json.dumps(list(self.runs_on), separators=(",", ":")), "kind": self.kind,
                "labels": ",".join(self.runs_on), "reason": self.reason, "lookup": self.lookup}


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _hosted(mode: str, reason: str, lookup: str = "skipped", found: Found | None = None, warning: str = "") -> Decision:
    return Decision(HOSTED_LABELS, KIND_HOSTED, mode, _flat(reason), lookup, found.matching if found else 0,
                    found.busy if found else 0, warning)


def _self_hosted(mode: str, labels: list[str], reason: str, lookup: str, found: Found | None = None, warning: str = "") -> Decision:
    return Decision(tuple(labels), KIND_SELF_HOSTED, mode, _flat(reason), lookup, found.matching if found else 0,
                    found.busy if found else 0, warning)


def _count(found: Found) -> str:
    return f"{found.matching} online ({found.idle} idle, {found.busy} busy)"


def decide(labels: list[str], mode: str, lookup: Lookup | None, repository: str, *, assume_online: bool = False) -> Decision:
    """The runner decision. ``lookup`` is None when no token is available to list runners (treated as unavailable).
    Raises ValueError for an unknown mode."""
    if mode not in MODES:
        raise ValueError(f"unknown runner mode {mode!r}; use one of {', '.join(MODES)}")
    if mode == "hosted":
        return _hosted(mode, "mode hosted: the runner list was not consulted; using ubuntu-latest")
    if mode == "auto" and not labels:
        return _hosted(mode, "no self-hosted runner labels are configured (input runner-labels or variable "
                             f"{LABELS_VARIABLE}); using ubuntu-latest")
    wanted = with_self_hosted(labels)
    shown = ", ".join(wanted)
    found: Found | None = None
    unavailable = ""
    if lookup is None:
        unavailable = "no token to list runners"
    else:
        found = find_runners(lookup, repository, wanted)
        if found.matching == 0 and found.errors:
            unavailable = "the runner list could not be read (" + "; ".join(found.errors) + ")"
    if mode == "self-hosted":
        if unavailable:
            return _self_hosted(mode, wanted, f"mode self-hosted: using [{shown}]; {unavailable}, so whether one is online is not known",
                                "unavailable", found, f"could not check for an online runner with [{shown}]: {unavailable}. The job waits for one.")
        assert found is not None
        if found.matching:
            return _self_hosted(mode, wanted, f"mode self-hosted: using [{shown}]; {_count(found)}", "ok", found)
        return _self_hosted(mode, wanted, f"mode self-hosted: using [{shown}]; no online runner with all of those labels", "ok", found,
                            f"no online self-hosted runner with [{shown}]. Mode self-hosted never falls back, so the job waits "
                            "in GitHub's queue until one comes online.")
    # auto
    if unavailable:
        if assume_online:
            return _self_hosted(mode, wanted, f"{unavailable}; assume-online is set, so using [{shown}]", "unavailable", found,
                                f"{unavailable}; assuming a runner with [{shown}] is online (assume-online).")
        return _hosted(mode, f"{unavailable}; assume-online is not set, so falling back to ubuntu-latest", "unavailable", found,
                       f"{unavailable}; fell back to GitHub-hosted. See docs/actions.md for the permission that lets the App list runners.")
    assert found is not None
    if found.matching:
        busy = " (all busy: the job queues behind the current one)" if found.busy == found.matching else ""
        return _self_hosted(mode, wanted, f"{_count(found)} runner(s) with [{shown}]{busy}; using the self-hosted runner", "ok", found)
    return _hosted(mode, f"no online runner with [{shown}]; falling back to ubuntu-latest", "ok", found)


# -- where a run actually executes -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class RunnerInfo:
    kind: str                # self-hosted | github-hosted
    labels: tuple[str, ...]
    os: str
    arch: str

    def event_fields(self) -> dict:
        d: dict = {"runner": self.kind}
        if self.labels:
            d["runner_labels"] = list(self.labels)
        if self.os:
            d["runner_os"] = self.os
        if self.arch:
            d["runner_arch"] = self.arch
        return d

    def marker_attrs(self) -> str:
        out = f" runner={token(self.kind)}"
        if self.labels:
            out += " runner_labels=" + ",".join(token(l) for l in self.labels)
        if self.os:
            out += f" runner_os={token(self.os)}"
        if self.arch:
            out += f" runner_arch={token(self.arch)}"
        return out


def token(value) -> str:
    """A marker attribute value: no whitespace, no ``>``, nothing that could end the comment."""
    return _TOKEN.sub("_", str(value)) or "_"


def runner_from_env(env: Mapping[str, str]) -> RunnerInfo | None:
    """Where this process runs, from the variables the runner sets (``RUNNER_ENVIRONMENT``, ``RUNNER_OS``,
    ``RUNNER_ARCH``) and the ones the workflow passes (``DF_RUNNER_KIND``, ``DF_RUNNER_LABELS``). ``RUNNER_ENVIRONMENT``
    is what the runner itself reports, so it wins over the decision. None when nothing says (a local run): the marker
    and the events then carry no runner fields, exactly as before DarkFactory#14."""
    kind = (env.get("RUNNER_ENVIRONMENT") or env.get("DF_RUNNER_KIND") or "").strip().lower()
    if kind not in (KIND_SELF_HOSTED, KIND_HOSTED):
        return None
    labels = tuple(x for x in (l.strip() for l in (env.get("DF_RUNNER_LABELS") or "").split(",")) if x)
    return RunnerInfo(kind, labels, (env.get("RUNNER_OS") or "").strip(), (env.get("RUNNER_ARCH") or "").strip())


# -- command line -----------------------------------------------------------------------------------------------------------

def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() == "true"


def _append(path: str | None, text: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)


def choose(env: Mapping[str, str], lookup: Lookup | None = None, out: Callable[[str], None] = print) -> int:
    """The ``choose-runner`` step. ``lookup`` defaults to ``gh api`` when ``GH_TOKEN`` is set (its value is never read)."""
    mode = (env.get("DF_RUNNER_MODE") or "auto").strip() or "auto"
    try:
        labels = preferred_labels(env.get("DF_RUNNER_LABELS_INPUT"), env.get("DF_RUNNER_LABELS_VAR"))
    except ValueError as exc:
        if mode == "auto":
            decision = _hosted(mode, f"the configured runner labels are unusable ({exc}); falling back to ubuntu-latest", warning=str(exc))
            labels = None
        else:
            out(f"::error title=Dark Factory runner::{exc}")
            return 2
    else:
        decision = None
    if decision is None:
        if lookup is None and (env.get("GH_TOKEN") or "").strip():
            lookup = gh_lookup
        try:
            decision = decide(labels or [], mode, lookup, (env.get("DF_REPOSITORY") or "").strip(),
                              assume_online=_truthy(env.get("DF_ASSUME_ONLINE")))
        except ValueError as exc:
            out(f"::error title=Dark Factory runner::{exc}")
            return 2
    for key, value in decision.outputs().items():
        _append(env.get("GITHUB_OUTPUT"), f"{key}={value}\n")
    out(f"runner: {decision.kind} {list(decision.runs_on)}: {decision.reason}")
    if decision.warning:
        out(f"::warning title=Dark Factory runner::{decision.warning}")
    _append(env.get("GITHUB_STEP_SUMMARY"),
            "## Runner\n\n" + f"- Mode: `{decision.mode}`\n- Chosen: `{decision.kind}`, `runs-on` = `{json.dumps(list(decision.runs_on))}`\n"
            + f"- Why: {decision.reason}\n- Runner list: {decision.lookup}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m darkfactory.runners", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("choose", help="decide the runs-on labels from the DF_RUNNER_* environment and write them to GITHUB_OUTPUT")
    ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    return choose(os.environ)


if __name__ == "__main__":
    raise SystemExit(main())

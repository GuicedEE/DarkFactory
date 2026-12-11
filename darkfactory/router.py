"""Provider and model routing (DarkFactory#12). The policy design is docs/routing.md; this module implements it.

::

    python -m darkfactory.router check POLICY.json
    python -m darkfactory.router route POLICY.json --role implementer [--label L ...] [--repo owner/repo]
        [--estimate N] [--workstream W] [--attempt K] [--unavailable provider ...]

What is here:

* :func:`load_policy` / :func:`validate_policy`: read and check a policy file. Unknown keys, an undeclared provider or
  profile, a duplicate rule id, a missing default, a bypass setting or a malformed value raise :class:`PolicyError` with
  every problem listed (fail closed: nothing is guessed). Rules that can never match are reported as ``Policy.warnings``.
* :func:`route` / :meth:`Router.route`: pick the first rule that matches (else the role default), order its candidates,
  skip the ones that cannot be used with a recorded reason, and return a :class:`Route`. When no candidate passes the
  route is *held* (``route.held``): the caller leaves the issue in Ready and writes nothing. The permission profile is
  the route's, never the candidate's, so a fallback never runs under a weaker one.
* :class:`Availability`: provider health (CLI installed, logged in) and the verdicts learned while running (a model the
  account cannot use, a quota limit), kept for the rest of the run.
* The recorded history the independence rule reads: run, repair and route markers on the issue's comments.
* :class:`RoutedExecutor`: an :class:`~darkfactory.executor.Executor` that runs a request on the executor its
  ``request.route`` names (``claude``, ``codex`` or ``freehand``), with the route's permission profile, model, effort and
  budget. ``freehand`` (DarkFactory#22, docs/freehand.md) is the optional, unapproved-by-default executor for the implementer
  role: it has no sandbox of its own and only runs where the runner is the sandbox.

Python 3.11+, standard library only. Nothing here reads a credential.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Callable, Sequence

from darkfactory.executor import (TOOL_PROFILES, ClaudeExecutor, Executor, ExecutorError, RunRequest, RunResult,
                                  assert_no_bypass)
from darkfactory.usage import Price, parse_pricing

ROLES = ("implementer", "scenario_author", "verifier", "diagnoser")
CHECKING_SIDE = frozenset({"scenario_author", "verifier"})
DOING_SIDE = frozenset({"implementer", "diagnoser"})
CLIS = ("claude", "codex", "freehand")
SKIP_REASONS = ("provider-disabled", "no-permission-profile", "profile-not-approved", "cli-missing", "not-logged-in",
                "model-not-accessible", "quota-exhausted", "independence-model", "independence-provider",
                "runner-refused", "version-mismatch")
FREEHAND_ROLES = frozenset({"implementer"})    # the only role Freehand may be routed to (docs/freehand.md)
DEFAULT_USD = 5.0     # the claude spend cap when a route names no usd budget

_TOP = {"version", "description", "providers", "permission_profiles", "independence", "defaults", "rules", "pricing"}
_PROVIDER = {"cli", "login", "enabled", "launcher"}
_PROVIDER_FREEHAND = {"api", "version", "sha256", "last_qualified"}     # DarkFactory#22: only for cli "freehand"
_INDEPENDENCE = {"require", "prefer_different_provider"}
_RULE = {"id", "match", "route", "note"}
_MATCH = {"role", "labels_any", "labels_all", "labels_none", "kind", "repo", "workstream", "estimate_min", "estimate_max",
          "attempt_min", "attempt_max"}
_ROUTE = {"profile", "budget", "candidates"}
_CANDIDATE = {"provider", "model", "effort", "note"}
_ENTRY_COMMON = {"approved", "note"}
_ENTRY = {"claude": _ENTRY_COMMON | {"permission_mode", "tool_profiles"},
          "codex": _ENTRY_COMMON | {"sandbox", "approval_policy", "network_access"},
          "freehand": _ENTRY_COMMON | {"isolation"}}
FREEHAND_ISOLATION = "ephemeral-github-hosted-runner"     # the one isolation a freehand profile entry may state
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FREEHAND_APIS = {"openai-responses": True, "anthropic": False}    # api -> qualified (docs/freehand.md)
_SECRET_WORDS = ("key", "token", "secret", "password", "credential")
_BYPASS_KEY = ("bypass", "skip-permissions", "danger", "yolo")
_BYPASS_VALUE = ("dangerously", "danger-full-access", "bypasspermissions", "--yolo", "full-auto")


class PolicyError(ValueError):
    """The routing policy is unusable. ``problems`` lists every reason; the message is one line per problem."""

    def __init__(self, problems: list[str], source: str = "routing policy"):
        self.problems = list(problems)
        super().__init__(f"invalid {source}:\n" + "\n".join(f"  - {p}" for p in self.problems))


# ------------------------------------------------------------------------------------------------ the policy

@dataclass(frozen=True)
class Provider:
    name: str
    cli: str
    enabled: bool = True
    launcher: tuple[str, ...] = ()
    # DarkFactory#22, cli "freehand" only: the model API Freehand talks to, the exact pinned release, the SHA-256 of its wheel
    # and the date the pin was last qualified live (None: never).
    api: str | None = None
    version: str | None = None
    sha256: str | None = None
    last_qualified: str | None = None

    @property
    def qualified(self) -> bool:
        """Freehand with the OpenAI Responses API is the one combination that is qualified; every other api is not."""
        return self.cli != "freehand" or FREEHAND_APIS.get(self.api or "", False)


@dataclass(frozen=True)
class Candidate:
    provider: str
    model: str | None = None        # None: the CLI's own default model
    effort: str | None = None
    note: str = ""

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model or 'default'}"


@dataclass(frozen=True)
class RouteSpec:
    profile: str
    minutes: float
    usd: float | None
    candidates: tuple[Candidate, ...]


@dataclass(frozen=True)
class Rule:
    id: str
    match: dict
    route: RouteSpec
    note: str = ""


@dataclass
class Policy:
    providers: dict[str, Provider]
    profiles: dict[str, dict[str, dict]]
    require: str
    prefer_different_provider: bool
    defaults: dict[str, RouteSpec]
    rules: list[Rule]
    description: str = ""
    warnings: list[str] = field(default_factory=list)
    pricing: dict[str, Price] = field(default_factory=dict)    # DarkFactory#21: "provider/model" -> price per million tokens; empty: no cost shown
    currency: str = "USD"


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _strs(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v)


def _walk_bypass(node, path: str, problems: list[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            low = str(k).lower()
            if any(w in low for w in _BYPASS_KEY):
                problems.append(f"{path}/{k}: looks like a bypass setting; none is allowed")
            _walk_bypass(v, f"{path}/{k}", problems)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk_bypass(v, f"{path}[{i}]", problems)
    elif isinstance(node, str):
        low = node.lower()
        if any(w in low for w in _BYPASS_VALUE):
            problems.append(f"{path}: {node!r} names a bypass flag or mode; none is allowed")


def _unknown(d: dict, allowed: set[str], where: str, problems: list[str]) -> None:
    for k in d:
        if k not in allowed:
            hint = " (a policy never carries a secret)" if any(w in str(k).lower() for w in _SECRET_WORDS) else ""
            problems.append(f"{where}: unknown key {k!r}{hint}")


def _check_match(m, where: str, problems: list[str]) -> None:
    if not isinstance(m, dict):
        problems.append(f"{where}: match must be an object")
        return
    _unknown(m, _MATCH, where, problems)
    if m.get("role") not in ROLES:
        problems.append(f"{where}: match.role must be one of {', '.join(ROLES)}")
    for k in ("labels_any", "labels_all", "labels_none", "repo"):
        if k in m and not _strs(m[k]):
            problems.append(f"{where}: match.{k} must be a list of non-empty strings")
    for k in ("kind", "workstream"):
        if k in m and not (isinstance(m[k], str) and m[k] or _strs(m[k]) and m[k]):
            problems.append(f"{where}: match.{k} must be a string or a list of strings")
    for k in ("estimate_min", "estimate_max"):
        if k in m and not _is_num(m[k]):
            problems.append(f"{where}: match.{k} must be a number")
    for k in ("attempt_min", "attempt_max"):
        if k in m and not (isinstance(m[k], int) and not isinstance(m[k], bool) and m[k] >= 1):
            problems.append(f"{where}: match.{k} must be an integer of 1 or more")
    for lo, hi in (("attempt_min", "attempt_max"), ("estimate_min", "estimate_max")):
        if _is_num(m.get(lo)) and _is_num(m.get(hi)) and m[lo] > m[hi]:
            problems.append(f"{where}: match.{lo} is greater than match.{hi}, so the rule can never match")


def _check_route(r, where: str, providers: dict, profiles: dict, problems: list[str], warnings: list[str]) -> RouteSpec | None:
    if not isinstance(r, dict):
        problems.append(f"{where}: route must be an object")
        return None
    _unknown(r, _ROUTE, where, problems)
    n0 = len(problems)
    profile = r.get("profile")
    if profile not in profiles:
        problems.append(f"{where}: route.profile {profile!r} is not a declared permission profile")
    budget = r.get("budget")
    minutes = usd = None
    if not isinstance(budget, dict):
        problems.append(f"{where}: route.budget must be an object with minutes")
    else:
        _unknown(budget, {"minutes", "usd"}, f"{where}: budget", problems)
        minutes, usd = budget.get("minutes"), budget.get("usd")
        if not _is_num(minutes) or minutes <= 0:
            problems.append(f"{where}: budget.minutes must be a number above 0")
        if usd is not None and (not _is_num(usd) or usd <= 0):
            problems.append(f"{where}: budget.usd must be a number above 0")
    cands: list[Candidate] = []
    raw = r.get("candidates")
    if not isinstance(raw, list) or not raw:
        problems.append(f"{where}: route.candidates must be a non-empty list")
        raw = []
    seen: set[tuple] = set()
    for i, c in enumerate(raw):
        cw = f"{where}: candidates[{i}]"
        if not isinstance(c, dict):
            problems.append(f"{cw} must be an object")
            continue
        _unknown(c, _CANDIDATE, cw, problems)
        prov = c.get("provider")
        if prov not in providers:
            problems.append(f"{cw}: provider {prov!r} is not declared in providers (an unknown provider is refused)")
            continue
        for k in ("model", "effort", "note"):
            if k in c and not (isinstance(c[k], str) and c[k].strip()):
                problems.append(f"{cw}: {k} must be a non-empty string")
        cand = Candidate(prov, c.get("model"), c.get("effort"), c.get("note", ""))
        if (cand.provider, cand.model, cand.effort) in seen:
            problems.append(f"{cw}: duplicate candidate {cand.label}")
        seen.add((cand.provider, cand.model, cand.effort))
        cands.append(cand)
        if profile in profiles and prov not in profiles[profile]:
            warnings.append(f"{where}: candidate {cand.label} has no entry in profile {profile!r}; it is always skipped "
                            "as no-permission-profile")
    if len(problems) > n0:
        return None
    return RouteSpec(profile, float(minutes), float(usd) if usd is not None else None, tuple(cands))


def _check_profiles(raw, providers: dict, problems: list[str]) -> dict:
    out: dict[str, dict[str, dict]] = {}
    if not isinstance(raw, dict) or not raw:
        problems.append("permission_profiles must be a non-empty object")
        return out
    for pname, by in raw.items():
        if not isinstance(by, dict):
            problems.append(f"permission_profiles.{pname} must be an object of provider entries")
            continue
        out[pname] = {}
        for prov, e in by.items():
            w = f"permission_profiles.{pname}.{prov}"
            if prov not in providers:
                problems.append(f"{w}: provider {prov!r} is not declared in providers")
                continue
            if not isinstance(e, dict):
                problems.append(f"{w} must be an object")
                continue
            cli = providers[prov].cli
            _unknown(e, _ENTRY[cli], w, problems)
            if not isinstance(e.get("approved"), bool):
                problems.append(f"{w}: approved must be true or false")
            if cli == "claude":
                if e.get("permission_mode") != "dontAsk":
                    problems.append(f"{w}: permission_mode must be 'dontAsk'")
                tp = e.get("tool_profiles")
                if not _strs(tp) and tp != []:
                    problems.append(f"{w}: tool_profiles must be a list drawn from {sorted(TOOL_PROFILES)}")
                elif any(t not in TOOL_PROFILES for t in tp):
                    problems.append(f"{w}: tool_profiles has unknown entries; available: {sorted(TOOL_PROFILES)}")
            elif cli == "freehand":
                if e.get("isolation") != FREEHAND_ISOLATION:
                    problems.append(f"{w}: isolation must be {FREEHAND_ISOLATION!r}: Freehand has no sandbox and no approval "
                                    "prompt, so the entry states that the runner is the sandbox (docs/freehand.md)")
            else:
                if e.get("sandbox") not in ("read-only", "workspace-write"):
                    problems.append(f"{w}: sandbox must be 'read-only' or 'workspace-write'")
                if e.get("approval_policy") != "never":
                    problems.append(f"{w}: approval_policy must be 'never'")
                if "network_access" in e and not isinstance(e["network_access"], bool):
                    problems.append(f"{w}: network_access must be true or false")
                if e.get("network_access") is True and e.get("sandbox") != "workspace-write":
                    problems.append(f"{w}: network_access is only meaningful with the workspace-write sandbox")
            out[pname][prov] = e
    return out


def _check_freehand_provider(p: dict, w: str, problems: list[str], warnings: list[str]):
    """The pin and the qualification facts of a ``freehand`` provider (DarkFactory#22). The version must be exact and the
    wheel's SHA-256 must be stated: Freehand is alpha, has no provenance attestations, and a range or ``latest`` would let the
    code that runs change without a decision. Returns (api, version, sha256, last_qualified)."""
    api = p.get("api", "openai-responses")
    if api not in FREEHAND_APIS:
        problems.append(f"{w}: api must be one of {', '.join(FREEHAND_APIS)} (openai-chat needs an address and key of its own and is not supported)")
    elif not FREEHAND_APIS[api]:
        warnings.append(f"{w}: api {api!r} is not qualified: the only tested combination is Freehand with OpenAI (Codex family) "
                        "models through the organisation key (docs/freehand.md)")
    version = p.get("version")
    if not (isinstance(version, str) and _VERSION.match(version)):
        problems.append(f"{w}: version must be one exact release such as 0.1.5 (not latest, a range or a pre-release): the package is alpha "
                        "and its code must not change without a decision")
        version = None
    sha256 = p.get("sha256")
    if not (isinstance(sha256, str) and _SHA256.match(sha256)):
        problems.append(f"{w}: sha256 must be the 64 lower-case hex digits of the pinned wheel (the package has no provenance "
                        "attestations, so the install is checked against a hash)")
        sha256 = None
    qualified_on = p.get("last_qualified")
    if qualified_on is not None and not (isinstance(qualified_on, str) and _DATE.match(qualified_on)):
        problems.append(f"{w}: last_qualified must be a date such as 2026-12-11, or null when this pin was never qualified live")
        qualified_on = None
    return api if api in FREEHAND_APIS else None, version, sha256, qualified_on


def validate_policy(d, source: str = "routing policy") -> Policy:
    """Check a decoded policy and return it. Raises :class:`PolicyError` listing every problem."""
    problems: list[str] = []
    warnings: list[str] = []
    if not isinstance(d, dict):
        raise PolicyError(["the policy must be a JSON object"], source)
    _unknown(d, _TOP, "policy", problems)
    if d.get("version") != 1 or isinstance(d.get("version"), bool):
        problems.append("version must be 1")
    _walk_bypass(d, "", problems)
    providers: dict[str, Provider] = {}
    raw_providers = d.get("providers")
    if not isinstance(raw_providers, dict) or not raw_providers:
        problems.append("providers must be a non-empty object")
        raw_providers = {}
    for name, p in raw_providers.items():
        w = f"providers.{name}"
        if not isinstance(p, dict):
            problems.append(f"{w} must be an object")
            continue
        _unknown(p, _PROVIDER | (_PROVIDER_FREEHAND if p.get("cli") == "freehand" else set()), w, problems)
        if p.get("cli") not in CLIS:
            problems.append(f"{w}: cli must be one of {', '.join(CLIS)} (an unknown provider is refused)")
            continue
        if p["cli"] == "freehand":
            if p.get("login") != "actions-secret":
                problems.append(f"{w}: login must be 'actions-secret' (Freehand has no login of its own here: the executor hands "
                                "it the organisation's model key from the environment of the run; a policy carries no secret)")
        elif p.get("login") != "cli-login":
            problems.append(f"{w}: login must be 'cli-login' (the CLI's own stored login; a policy carries no secret)")
        if "enabled" in p and not isinstance(p["enabled"], bool):
            problems.append(f"{w}: enabled must be true or false")
        launcher = p.get("launcher", [])
        if not _strs(launcher):
            problems.append(f"{w}: launcher must be a list of strings, for example [\"wsl\", \"-d\", \"Ubuntu\", \"--\"]")
            launcher = []
        elif launcher and p["cli"] != "codex":
            problems.append(f"{w}: launcher is supported for the codex provider only")
        try:
            assert_no_bypass(list(launcher))
        except ExecutorError as exc:
            problems.append(f"{w}: launcher: {exc}")
        api = version = sha256 = qualified_on = None
        if p["cli"] == "freehand":
            api, version, sha256, qualified_on = _check_freehand_provider(p, w, problems, warnings)
        providers[name] = Provider(name, p["cli"], p.get("enabled", True) is not False, tuple(launcher), api, version, sha256,
                                   qualified_on)
    profiles = _check_profiles(d.get("permission_profiles"), providers, problems)
    ind = d.get("independence")
    require, prefer = "model", False
    if not isinstance(ind, dict):
        problems.append("independence must be an object")
    else:
        _unknown(ind, _INDEPENDENCE, "independence", problems)
        require = ind.get("require", "model")
        if require not in ("model", "provider"):
            problems.append("independence.require must be 'model' or 'provider'")
        prefer = ind.get("prefer_different_provider", False)
        if not isinstance(prefer, bool):
            problems.append("independence.prefer_different_provider must be true or false")
    defaults: dict[str, RouteSpec] = {}
    raw_defaults = d.get("defaults")
    if not isinstance(raw_defaults, dict):
        problems.append("defaults must be an object with one route for each of " + ", ".join(ROLES))
        raw_defaults = {}
    for role in raw_defaults:
        if role not in ROLES:
            problems.append(f"defaults: unknown role {role!r}")
    for role in ROLES:
        if role not in raw_defaults:
            problems.append(f"defaults.{role} is missing: every role needs a default route")
        else:
            spec = _check_route(raw_defaults[role], f"defaults.{role}", providers, profiles, problems, warnings)
            if spec:
                defaults[role] = spec
    rules: list[Rule] = []
    raw_rules = d.get("rules", [])
    if not isinstance(raw_rules, list):
        problems.append("rules must be a list")
        raw_rules = []
    ids: set[str] = set()
    for i, r in enumerate(raw_rules):
        w = f"rules[{i}]"
        if not isinstance(r, dict):
            problems.append(f"{w} must be an object")
            continue
        rid = r.get("id")
        if not isinstance(rid, str) or not rid.strip():
            problems.append(f"{w}: id must be a non-empty string")
            rid = f"#{i}"
        elif rid in ids:
            problems.append(f"{w}: duplicate rule id {rid!r}")
        ids.add(rid)
        w = f"rule {rid}"
        _unknown(r, _RULE, w, problems)
        _check_match(r.get("match"), w, problems)
        spec = _check_route(r.get("route"), w, providers, profiles, problems, warnings)
        if spec and isinstance(r.get("match"), dict):
            rules.append(Rule(rid, dict(r["match"]), spec, r.get("note", "")))
    for where, role, spec in [(f"defaults.{r}", r, sp) for r, sp in defaults.items()] + \
            [(f"rule {ru.id}", ru.match.get("role"), ru.route) for ru in rules]:
        for cand in spec.candidates:
            if providers[cand.provider].cli == "freehand" and role not in FREEHAND_ROLES:
                problems.append(f"{where}: candidate {cand.label} routes the {role} role to Freehand; it may only run the "
                                f"{', '.join(sorted(FREEHAND_ROLES))} role (it has no sandbox, and only the trusted delivery step may touch git)")
    currency, pricing = parse_pricing(d.get("pricing"), set(providers), problems)
    if problems:
        raise PolicyError(problems, source)
    pol = Policy(providers, profiles, require, prefer, defaults, rules, str(d.get("description", "")), warnings, pricing, currency)
    pol.warnings += dead_rules(rules)
    pol.warnings += _unpriced_models(pol)
    return pol


def _unpriced_models(pol: Policy) -> list[str]:
    """With a pricing section, say which routed models have no price (their cost reads unavailable) and which prices no
    candidate uses (probably a typo). A policy without prices says nothing."""
    if not pol.pricing:
        return []
    used = {c.label for spec in [*pol.defaults.values(), *(r.route for r in pol.rules)] for c in spec.candidates}
    out = [f"pricing: no price for {m}; its cost is shown as unavailable" for m in sorted(used - set(pol.pricing))]
    out += [f"pricing: {m} is priced but no route names it" for m in sorted(set(pol.pricing) - used)]
    return out


def load_policy(path: str | Path) -> Policy:
    """Read and validate a policy file (fails closed, :class:`PolicyError`)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
        data = json.loads(text)
    except OSError as exc:
        raise PolicyError([f"cannot read {path}: {exc}"], str(path)) from exc
    except ValueError as exc:
        raise PolicyError([f"{path} is not valid JSON: {exc}"], str(path)) from exc
    return validate_policy(data, str(path))


# ------------------------------------------------------------------------------------------ dead rules

def _as_list(v) -> list:
    return [v] if isinstance(v, str) else list(v or [])


def _covers(a: dict, b: dict) -> bool:
    """True when every issue and attempt matched by rule match ``b`` is also matched by ``a`` (conservative: False when unsure)."""
    if a.get("role") != b.get("role"):
        return False
    if "labels_any" in a:
        ba = set(b.get("labels_any", ()))
        if not ((ba and ba <= set(a["labels_any"])) or (set(b.get("labels_all", ())) & set(a["labels_any"]))):
            return False
    if "labels_all" in a and not set(a["labels_all"]) <= set(b.get("labels_all", ())):
        return False
    if "labels_none" in a and not set(a["labels_none"]) <= set(b.get("labels_none", ())):
        return False
    for k in ("kind", "workstream"):
        if k in a and not (k in b and set(_as_list(b[k])) <= set(_as_list(a[k]))):
            return False
    if "repo" in a:
        if "repo" not in b:
            return False
        for g in b["repo"]:
            if not any(fnmatchcase(g, pat) for pat in a["repo"]) and g not in a["repo"]:
                return False
    if "estimate_min" in a and not ("estimate_min" in b and b["estimate_min"] >= a["estimate_min"]):
        return False
    if "estimate_max" in a and not ("estimate_max" in b and b["estimate_max"] <= a["estimate_max"]):
        return False
    if a.get("attempt_min", 1) > b.get("attempt_min", 1):
        return False
    if "attempt_max" in a and not ("attempt_max" in b and b["attempt_max"] <= a["attempt_max"]):
        return False
    return True


def dead_rules(rules: Sequence[Rule]) -> list[str]:
    """Warnings for rules that can never be reached because an earlier rule matches everything they match."""
    out = []
    for i, later in enumerate(rules):
        for earlier in rules[:i]:
            if _covers(earlier.match, later.match):
                out.append(f"rule {later.id} is dead: the earlier rule {earlier.id} matches everything it matches "
                           "(the first match wins); move it before that rule or remove it")
                break
    return out


# --------------------------------------------------------------------------------------------- the issue

@dataclass(frozen=True)
class IssueAttrs:
    key: str
    repo: str
    labels: tuple[str, ...] = ()
    workstream: str | None = None
    estimate: float | None = None

    @property
    def kind(self) -> str | None:
        """The value of the issue's single ``kind:`` label (``kind: design`` and ``kind:design`` both give ``design``, as the
        board validator reads the prefix), else None (no label, or several)."""
        kinds = {l[len("kind:"):].strip() for l in self.labels if l.lower().startswith("kind:")}
        return next(iter(kinds)) if len(kinds) == 1 else None

    @classmethod
    def from_item(cls, item) -> "IssueAttrs":
        return cls(item.key, item.repo, tuple(item.labels or ()), item.workstream, item.estimate)


def rule_matches(m: dict, a: IssueAttrs, role: str, attempt: int) -> bool:
    """All keys present in ``m`` hold (AND); an absent key matches anything (docs/routing.md, Match keys)."""
    if m.get("role") != role:
        return False
    labels = set(a.labels)
    if "labels_any" in m and not labels & set(m["labels_any"]):
        return False
    if "labels_all" in m and not set(m["labels_all"]) <= labels:
        return False
    if "labels_none" in m and labels & set(m["labels_none"]):
        return False
    if "kind" in m and (a.kind is None or a.kind not in _as_list(m["kind"])):
        return False
    if "repo" in m and not any(fnmatchcase(a.repo, g) for g in m["repo"]):
        return False
    if "workstream" in m and a.workstream not in _as_list(m["workstream"]):
        return False
    if "estimate_min" in m and (a.estimate is None or a.estimate < m["estimate_min"]):
        return False
    if "estimate_max" in m and (a.estimate is None or a.estimate > m["estimate_max"]):
        return False
    if "attempt_min" in m and attempt < m["attempt_min"]:
        return False
    if "attempt_max" in m and attempt > m["attempt_max"]:
        return False
    return True


# ---------------------------------------------------------------------------------- history on the issue

_TOKEN = re.compile(r"[^\w.:/+@-]")
_ROUTE_MARK = re.compile(r"<!--\s*dark-factory:(run|repair|route)(?![\w-])([^>]*?)-->")
_ATTR = re.compile(r"(\w+)=(\S+)")


def token(value) -> str:
    """A marker attribute value: no whitespace, no ``>``, nothing that could end the comment."""
    return _TOKEN.sub("_", str(value)) or "_"


def model_id(provider: str, model: str | None) -> str:
    """The identity independence compares: the model name, or that provider's own default."""
    return model if model and model != "default" else f"{provider}:default"


@dataclass(frozen=True)
class RunRecord:
    """One run recorded on the issue: who did it, as a marker says."""
    role: str
    provider: str
    model: str            # as recorded; ``default`` when the policy named none
    effort: str | None = None
    attempt: int | None = None
    rule: str | None = None
    source: str = "run"   # run | repair | route

    @property
    def model_id(self) -> str:
        return model_id(self.provider, self.model)


def collect_runs(comments: Sequence[str], key: str) -> list[RunRecord]:
    """The routed runs recorded on the issue: started run markers, started repair markers and route markers that carry
    ``role``, ``provider`` and ``model``. Markers of other issues, unrouted markers (made before routing existed) and
    malformed ones are ignored."""
    out: list[RunRecord] = []
    for text in comments:
        for m in _ROUTE_MARK.finditer(text):
            a = dict(_ATTR.findall(m.group(2)))
            if a.get("issue") != key or not (a.get("role") in ROLES and a.get("provider") and a.get("model")):
                continue
            if m.group(1) != "route" and a.get("state") != "started":
                continue
            out.append(RunRecord(a["role"], a["provider"], a["model"], a.get("effort"),
                                 int(a["attempt"]) if a.get("attempt", "").isdigit() else None, a.get("rule"), m.group(1)))
    return out


def routing_attempt(comments: Sequence[str], key: str) -> int:
    """One more than the executions already started on the issue: started run markers plus started repair markers."""
    n = 0
    for text in comments:
        for m in _ROUTE_MARK.finditer(text):
            a = dict(_ATTR.findall(m.group(2)))
            if m.group(1) in ("run", "repair") and a.get("issue") == key and a.get("state") == "started":
                n += 1
    return n + 1


# ----------------------------------------------------------------------------------------------- the route

@dataclass(frozen=True)
class Skip:
    provider: str
    model: str | None
    reason: str
    detail: str = ""

    def to_dict(self) -> dict:
        d = {"provider": self.provider, "model": self.model, "reason": self.reason}
        if self.detail:
            d["detail"] = self.detail
        return d


@dataclass
class Route:
    """The decision for one issue, role and attempt. ``held`` when no candidate could be used."""
    role: str
    attempt: int
    rule: str                       # the matching rule's id, or ``default:<role>``
    profile: str
    budget_minutes: float
    budget_usd: float | None
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    permission: dict = field(default_factory=dict)     # the profile's entry for the chosen provider (what the executor turns into flags)
    launcher: tuple[str, ...] = ()
    skipped: list[Skip] = field(default_factory=list)
    why: str = ""
    held_reason: str = ""
    executor_version: str | None = None      # DarkFactory#22: the pinned release of a Freehand route, recorded in the run marker

    @property
    def held(self) -> bool:
        return self.provider is None

    @property
    def model_name(self) -> str:
        return self.model or "default"

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model_name}" if self.provider else "(held)"

    def budget(self) -> dict:
        b: dict = {"minutes": self.budget_minutes}
        if self.budget_usd is not None:
            b["usd"] = self.budget_usd
        return b

    def event_fields(self) -> dict:
        """Fields of the ``route`` and ``route_held`` events (docs/routing.md, Recording)."""
        d = {"role": self.role, "attempt": self.attempt, "rule": self.rule, "skipped": [s.to_dict() for s in self.skipped]}
        if self.held:
            d["reason"] = self.held_reason
        else:
            d.update(provider=self.provider, model=self.model_name, effort=self.effort, profile=self.profile,
                     budget=self.budget(), why=self.why)
            if self.executor_version:
                d["executor_version"] = self.executor_version
        return d

    def attrs(self) -> dict:
        """The provider, model and effort fields added to ``dispatch``, ``executor_finished`` and the repair events."""
        d = {"provider": self.provider, "model": self.model_name}
        if self.effort:
            d["effort"] = self.effort
        d["rule"] = self.rule
        if self.executor_version:
            d["executor_version"] = self.executor_version
        return d


def marker_attrs(route: Route) -> str:
    """`` role=... provider=... model=... [effort=...] rule=...``: appended to a started run or repair marker."""
    out = f" role={token(route.role)} provider={token(route.provider)} model={token(route.model_name)}"
    if route.effort:
        out += f" effort={token(route.effort)}"
    out += f" rule={token(route.rule)}"
    if route.executor_version:
        out += f" executor_version={token(route.executor_version)}"
    return out


def format_route_marker(key: str, route: Route, *, fallback_from: str | None = None) -> str:
    extra = f" fallback_from={token(fallback_from)}" if fallback_from else ""
    return f"<!-- dark-factory:route issue={key} attempt={route.attempt}{marker_attrs(route)}{extra} -->"


# ---------------------------------------------------------------------------------------- availability

class Availability:
    """What the router knows about each provider and model right now.

    ``health(provider)`` returns ``None`` when the provider is usable or ``(reason, detail)`` with reason ``cli-missing`` or
    ``not-logged-in``; it is asked once per provider and the answer kept (call :meth:`refresh` to ask again). Verdicts
    learned while running (:meth:`mark_model`, :meth:`mark_provider`) are kept for the rest of the run, so the same dead
    end is not tried twice. With no ``health`` every provider is assumed available (tests, rehearsals)."""

    def __init__(self, health: Callable[[str], tuple[str, str] | None] | None = None):
        self._health = health
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[str, str] | None] = {}
        self._providers: dict[str, tuple[str, str]] = {}
        self._models: dict[tuple[str, str], tuple[str, str]] = {}

    @classmethod
    def fixed(cls, **unavailable: tuple[str, str] | str) -> "Availability":
        """``Availability.fixed(codex=("not-logged-in", "no login"))`` for tests; a bare string is the reason."""
        table = {k: ((v, v) if isinstance(v, str) else v) for k, v in unavailable.items()}
        return cls(lambda p: table.get(p))

    def check(self, provider: str, model: str | None) -> tuple[str, str] | None:
        with self._lock:
            if provider in self._providers:
                return self._providers[provider]
            if (provider, model_id(provider, model)) in self._models:
                return self._models[(provider, model_id(provider, model))]
            if provider not in self._cache:
                self._cache[provider] = self._health(provider) if self._health else None
            return self._cache[provider]

    def mark_provider(self, provider: str, reason: str, detail: str = "") -> None:
        with self._lock:
            self._providers[provider] = (reason, detail)

    def mark_model(self, provider: str, model: str | None, reason: str, detail: str = "") -> None:
        with self._lock:
            self._models[(provider, model_id(provider, model))] = (reason, detail)

    def refresh(self) -> None:
        with self._lock:
            self._cache.clear()
            self._providers.clear()
            self._models.clear()


# ------------------------------------------------------------------------------------------- the router

def select_route(policy: Policy, a: IssueAttrs, role: str, attempt: int) -> tuple[str, RouteSpec]:
    """First rule whose match holds, in file order; else the role default. Returns (rule id, route)."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}; roles: {', '.join(ROLES)}")
    for rule in policy.rules:
        if rule_matches(rule.match, a, role, attempt):
            return rule.id, rule.route
    return f"default:{role}", policy.defaults[role]


def route(policy: Policy, attrs: IssueAttrs, role: str, attempt: int, availability: Availability | None = None,
          history: Sequence[RunRecord] = ()) -> Route:
    """Route one issue, role and attempt (docs/routing.md, Evaluation). ``history`` is the issue's recorded runs
    (:func:`collect_runs`), which the independence rule reads. Never raises for an unusable candidate: it is skipped with
    a reason, and when none passes the returned route is held."""
    availability = availability or Availability()
    rule_id, spec = select_route(policy, attrs, role, attempt)
    other_roles = DOING_SIDE if role in CHECKING_SIDE else CHECKING_SIDE
    others = [r for r in history if r.role in other_roles]
    used_models = {r.model_id for r in others}
    used_providers = {r.provider for r in others}
    cands = list(spec.candidates)
    if policy.prefer_different_provider and others:
        cands = [c for c in cands if c.provider not in used_providers] + [c for c in cands if c.provider in used_providers]
    base = Route(role, attempt, rule_id, spec.profile, spec.minutes, spec.usd)
    where = f"rule {rule_id}" if not rule_id.startswith("default:") else f"the {role} default (no rule matched)"
    entries = policy.profiles[spec.profile]
    for cand in cands:
        prov = policy.providers[cand.provider]
        skip = None
        entry = entries.get(cand.provider)
        if not prov.enabled:
            skip = Skip(cand.provider, cand.model, "provider-disabled", "enabled is false in the policy")
        elif entry is None:
            skip = Skip(cand.provider, cand.model, "no-permission-profile",
                        f"profile {spec.profile!r} has no entry for {cand.provider}")
        elif not entry["approved"]:
            skip = Skip(cand.provider, cand.model, "profile-not-approved",
                        f"profile {spec.profile!r} for {cand.provider} is written down but not approved")
        else:
            bad = availability.check(cand.provider, cand.model)
            if bad:
                skip = Skip(cand.provider, cand.model, bad[0], bad[1])
            elif others:
                mid = model_id(cand.provider, cand.model)
                if policy.require == "provider" and cand.provider in used_providers:
                    skip = Skip(cand.provider, cand.model, "independence-provider",
                                f"the other side already used provider {cand.provider}")
                elif policy.require == "model" and mid in used_models:
                    skip = Skip(cand.provider, cand.model, "independence-model",
                                f"the other side already used model {mid}")
        if skip:
            base.skipped.append(skip)
            continue
        base.provider, base.model, base.effort = cand.provider, cand.model, cand.effort
        base.permission, base.launcher = dict(entry), prov.launcher
        if prov.cli == "freehand":
            base.executor_version = prov.version
        n = len(base.skipped)
        base.why = (f"{where} matched first; chose {cand.label}"
                    + (f" at effort {cand.effort}" if cand.effort else "") + f" under profile {spec.profile}"
                    + (f"; skipped {n}: " + "; ".join(f"{s.provider}/{s.model or 'default'} {s.reason}" for s in base.skipped) if n else ""))
        return base
    conflict = sorted(used_models) if any(s.reason.startswith("independence") for s in base.skipped) else []
    base.held_reason = (f"no provider is available for {role} (attempt {attempt}, {where}): "
                        + "; ".join(f"{s.provider}/{s.model or 'default'}: {s.reason}" + (f" ({s.detail})" if s.detail else "")
                                    for s in base.skipped)
                        + (f"; models in conflict: {', '.join(conflict)}" if conflict else ""))
    base.why = base.held_reason
    return base


class Router:
    """A policy and the availability it is evaluated against. The orchestrator holds one of these."""

    def __init__(self, policy: Policy, availability: Availability | None = None):
        self.policy = policy
        self.availability = availability or Availability()

    @classmethod
    def from_file(cls, path: str | Path, availability: Availability | None = None) -> "Router":
        return cls(load_policy(path), availability)

    def route(self, attrs: IssueAttrs, role: str, attempt: int, history: Sequence[RunRecord] = ()) -> Route:
        return route(self.policy, attrs, role, attempt, self.availability, history)

    def route_issue(self, item, role: str, comments: Sequence[str]) -> Route:
        """Route a board item from its comments: the attempt number and the independence history are read from them."""
        return self.route(IssueAttrs.from_item(item), role, routing_attempt(comments, item.key), collect_runs(comments, item.key))

    def execute(self, executor: Executor, req: RunRequest, first: Route, decide: Callable[[], Route],
                on_fallback: Callable[[Route, Route], None] | None = None) -> tuple[RunResult, Route]:
        """Run ``req`` on ``first``. When the executor reports that the run could not start (``details["unavailable"]``: a
        model the account cannot use, no login) the verdict is remembered, ``decide()`` picks the next candidate and the
        request runs again, without spending the attempt. Returns the last result and the route it ran on; that route is
        held when nothing was left to try. A quota signal (``details["provider_limit"]``) from a run that did start is
        remembered for later routes, and the run stays what it was."""
        current = first
        for _ in range(32):
            req.route = current
            result = executor.run(req)
            limit = result.details.get("provider_limit")
            if isinstance(limit, dict):
                self.availability.mark_provider(current.provider, limit.get("reason", "quota-exhausted"), str(limit.get("detail", "")))
            u = result.details.get("unavailable")
            if not isinstance(u, dict):
                return result, current
            reason = u.get("reason", "model-not-accessible")
            if reason == "model-not-accessible":
                self.availability.mark_model(current.provider, current.model, reason, str(u.get("detail", "")))
            else:
                self.availability.mark_provider(current.provider, reason, str(u.get("detail", "")))
            nxt = decide()
            if on_fallback and not nxt.held:
                on_fallback(current, nxt)
            if nxt.held:
                return result, nxt
            current = nxt
        raise RuntimeError("routing did not settle after 32 fallbacks")


# --------------------------------------------------------------------------------------- the executor

class RoutedExecutor:
    """An :class:`~darkfactory.executor.Executor` that runs each request on the executor its ``request.route`` names.

    ``claude`` routes become a :class:`~darkfactory.executor.ClaudeExecutor` with the route's model, tool profiles (an empty
    list is read-only: Read, Glob and Grep) and spend cap; ``codex`` routes become a
    :class:`~darkfactory.codex_executor.CodexExecutor` with the profile's sandbox and network setting, the provider's
    launcher prefix and the route's model and effort; ``freehand`` routes become a
    :class:`~darkfactory.freehand_executor.FreehandExecutor` at the policy's pinned version. The time cap is the route's ``budget.minutes`` for both. An entry that
    is not ``approved`` is refused here as well as in the router. ``preflight`` checks nothing per provider: provider
    health goes through :meth:`health` into the router's :class:`Availability`."""

    def __init__(self, policy: Policy, *, claude_cmd: list[str] | str | None = None, codex_cmd: list[str] | str | None = None,
                 extra_allow: list[str] = (), keep_clones: bool = False, log_dir: str | None = None,
                 factories: dict[str, Callable[[Route, RunRequest], Executor]] | None = None, clone: bool = True,
                 skip_git_repo_check: bool = False, freehand_cmd: list[str] | str | None = None):
        self.policy, self.claude_cmd, self.codex_cmd, self.freehand_cmd = policy, claude_cmd, codex_cmd, freehand_cmd
        self.extra_allow, self.keep_clones, self.log_dir, self.clone = list(extra_allow), keep_clones, log_dir, clone
        self.skip_git_repo_check = skip_git_repo_check
        self.factories = dict(factories or {})
        self._made: list = []
        self._lock = threading.Lock()

    def _build(self, route: Route, req: RunRequest | None = None) -> Executor:
        if route.provider in self.factories:
            return self.factories[route.provider](route, req)
        cli = self.policy.providers[route.provider].cli
        if not route.permission.get("approved"):
            raise ExecutorError(f"profile {route.profile!r} is not approved for {route.provider}; refusing to run")
        seconds = route.budget_minutes * 60
        if cli == "claude":
            tools = tuple(route.permission.get("tool_profiles", ()))
            return ClaudeExecutor(self.claude_cmd, profiles=tools, extra_allow=self.extra_allow if tools else (),
                                  model=route.model, max_budget_usd=route.budget_usd or DEFAULT_USD, timeout_s=seconds,
                                  keep_clones=self.keep_clones, log_dir=self.log_dir, clone=self.clone, read_only=not tools)
        if cli == "freehand":
            from darkfactory.freehand_executor import FreehandExecutor
            prov = self.policy.providers[route.provider]
            return FreehandExecutor(self.freehand_cmd, version=prov.version, api=prov.api or "openai-responses",
                                    model=route.model, effort=route.effort, timeout_s=seconds, keep_clones=self.keep_clones,
                                    log_dir=self.log_dir, clone=self.clone)
        from darkfactory.codex_executor import CodexExecutor
        p = route.permission
        return CodexExecutor(self.codex_cmd, launcher=list(route.launcher), sandbox=p["sandbox"],
                             network_access=bool(p.get("network_access", False)), model=route.model, effort=route.effort,
                             timeout_s=seconds, keep_clones=self.keep_clones, log_dir=self.log_dir, clone=self.clone,
                             skip_git_repo_check=self.skip_git_repo_check)

    def health(self, provider: str) -> tuple[str, str] | None:
        """``None`` when ``provider``'s CLI is installed and (for codex) logged in; else (reason, detail).

        The claude login is not probed: a CLI that is not logged in fails its first start with "Not logged in", which the
        executor reports as unavailability (reason ``not-logged-in``) and the router remembers."""
        cli = self.policy.providers[provider].cli
        if cli == "claude":
            problems = ClaudeExecutor(self.claude_cmd).preflight()
            return ("cli-missing", "; ".join(problems)) if problems else None
        if cli == "freehand":
            from darkfactory.freehand_executor import FreehandExecutor
            prov = self.policy.providers[provider]
            return FreehandExecutor(self.freehand_cmd, version=prov.version, api=prov.api or "openai-responses").health()
        from darkfactory.codex_executor import CodexExecutor
        return CodexExecutor(self.codex_cmd, launcher=list(self.policy.providers[provider].launcher)).health()

    def preflight(self) -> list[str]:
        return []

    def run(self, req: RunRequest) -> RunResult:
        route = req.route
        if not isinstance(route, Route) or route.held:
            return RunResult(ok=False, error="the request carries no routing decision; refusing to guess a provider")
        try:
            ex = self._build(route, req)
        except ExecutorError as exc:
            return RunResult(ok=False, error=str(exc))
        with self._lock:
            self._made.append(ex)
        result = ex.run(req)
        result.details.setdefault("provider", route.provider)
        result.details.setdefault("model", route.model_name)
        return result

    def abort(self) -> None:
        with self._lock:
            made = list(self._made)
        for ex in made:
            abort = getattr(ex, "abort", None)
            if abort:
                abort()


# ------------------------------------------------------------------------------------------------ CLI

def _cmd_check(args) -> int:
    try:
        pol = load_policy(args.policy)
    except PolicyError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"{args.policy}: valid; {len(pol.providers)} provider(s), {len(pol.profiles)} profile(s), {len(pol.rules)} rule(s)")
    for w in pol.warnings:
        print(f"warning: {w}")
    return 0


def _cmd_route(args) -> int:
    try:
        pol = load_policy(args.policy)
    except PolicyError as exc:
        print(exc, file=sys.stderr)
        return 2
    avail = Availability.fixed(**{p: ("cli-missing", "marked unavailable on the command line") for p in args.unavailable})
    attrs = IssueAttrs("cli/issue#0", args.repo, tuple(args.label), args.workstream, args.estimate)
    r = route(pol, attrs, args.role, args.attempt, avail)
    print(json.dumps({"held": r.held, **r.event_fields()}, indent=2))
    return 1 if r.held else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m darkfactory.router", description="Check a routing policy or explain one route.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="validate a policy file and list rules that can never match")
    c.add_argument("policy")
    c.set_defaults(fn=_cmd_check)
    r = sub.add_parser("route", help="show the route for an issue described on the command line (every provider assumed available)")
    r.add_argument("policy")
    r.add_argument("--role", required=True, choices=ROLES)
    r.add_argument("--label", action="append", default=[])
    r.add_argument("--repo", default="owner/repo")
    r.add_argument("--workstream")
    r.add_argument("--estimate", type=float)
    r.add_argument("--attempt", type=int, default=1)
    r.add_argument("--unavailable", action="append", default=[], metavar="PROVIDER")
    r.set_defaults(fn=_cmd_route)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

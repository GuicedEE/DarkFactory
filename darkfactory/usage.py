"""What a run used: tokens, model, effort, duration and an optional cost estimate (DarkFactory#21).

Three things live here, none of which talks to a service:

* :func:`parse_codex_events` reads the JSON-lines stream of ``codex exec --json`` and returns the token usage, the last agent
  message and any reported error. The parsing is tolerant: a line that is not JSON, an event type it does not know and a field
  it does not expect are skipped, and a stream without usage returns ``None``. A missing figure is **unavailable**, never zero.
* :func:`from_codex` and :func:`from_claude` turn what each CLI reports into one shape (the keys the Claude executor has
  recorded since DarkFactory#8): ``input_tokens`` is the input that was **not** served from the prompt cache,
  ``cache_read_input_tokens`` is the input that was, ``output_tokens`` is the output (for Codex it includes reasoning tokens).
  Codex reports ``input_tokens`` *including* ``cached_input_tokens``; the conversion subtracts it.
* :class:`RunFacts` is one run (one issue, one role, one attempt) and :func:`render_table`, :func:`totals_line` and
  :func:`run_line` print it for the job summary and for the comments the orchestrator posts. :class:`Price` and
  :func:`estimate_cost` turn tokens into an estimated cost from the prices a maintainer put in the routing policy; with no
  prices there is no cost and no cost column.

Python 3.11+, standard library only.
"""
from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass, field

UNAVAILABLE = "unavailable"

# The one token shape this project records, and what the three columns of the table add up.
INPUT, OUTPUT, CACHED, CACHE_WRITE = "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"
USAGE_KEYS = (INPUT, OUTPUT, CACHE_WRITE, CACHED)

# What `codex exec --json` puts in the `usage` of a `turn.completed` event (codex-rs/exec/src/exec_events.rs `Usage`).
CODEX_KEYS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens", "reasoning_output_tokens")


def count(value) -> int | None:
    """A token count: a non-negative integer that is not a boolean. Anything else is not a count."""
    return value if type(value) is int and value >= 0 else None


# ------------------------------------------------------------------------------------------- the Codex event stream

@dataclass
class CodexStream:
    events: int = 0                          # lines that were JSON objects with a string "type"
    usage: dict | None = None                # the Codex keys, summed over every turn.completed that reported usage
    turns_with_usage: int = 0
    last_message: str | None = None          # text of the last completed agent_message item
    thread_id: str | None = None
    errors: list[str] = field(default_factory=list)


def parse_codex_events(text: str) -> CodexStream:
    """Read the stdout of ``codex exec --json``. Never raises: whatever cannot be read is skipped."""
    out = CodexStream()
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or not isinstance(ev.get("type"), str):
            continue
        out.events += 1
        kind = ev["type"]
        if kind == "turn.completed":
            usage = ev.get("usage")
            if isinstance(usage, dict):
                got = {k: n for k in CODEX_KEYS if (n := count(usage.get(k))) is not None}
                if got:
                    out.turns_with_usage += 1
                    total = out.usage or {}
                    for k, n in got.items():
                        total[k] = total.get(k, 0) + n
                    out.usage = total
        elif kind == "item.completed":
            item = ev.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                out.last_message = item["text"]
        elif kind == "thread.started" and isinstance(ev.get("thread_id"), str):
            out.thread_id = ev["thread_id"]
        elif kind in ("turn.failed", "error"):
            err = ev.get("error") if isinstance(ev.get("error"), dict) else ev
            if isinstance(err.get("message"), str) and len(out.errors) < 5:
                out.errors.append(err["message"][:300])
    return out


def from_codex(raw: dict | None) -> dict | None:
    """The project's token shape from the summed Codex usage, or ``None`` when it cannot be stated honestly.

    ``None`` when input or output is missing, or when more input is reported as cached than as input in total (the numbers
    contradict each other, so none of them is used). A missing ``cached_input_tokens`` leaves the cached figure out: the
    input is then the CLI's total and the cached column reads unavailable."""
    if not isinstance(raw, dict):
        return None
    total_in, out = count(raw.get("input_tokens")), count(raw.get("output_tokens"))
    if total_in is None or out is None:
        return None
    cached = count(raw.get("cached_input_tokens"))
    if cached is None:
        return {INPUT: total_in, OUTPUT: out}
    if cached > total_in:
        return None
    return {INPUT: total_in - cached, OUTPUT: out, CACHED: cached}


# What `freehand -p --json` puts in the `usage` of its last (`result`) event (ui.run_headless of freehand-ai 0.1.5): the totals
# of the session meta. `input_tokens` is the Responses API figure, which includes the cached and the cache-written tokens.
FREEHAND_KEYS = ("model_calls", "tool_calls", "input_tokens", "cached_tokens", "cache_write_tokens", "output_tokens", "cost_usd")


@dataclass
class FreehandStream:
    events: int = 0                          # lines that were JSON objects with a string "type"
    result: dict | None = None               # the last `result` event
    session: str | None = None               # the session id of the `session` event
    errors: list[str] = field(default_factory=list)


def parse_freehand_events(text: str) -> FreehandStream:
    """Read the stdout of ``freehand -p --json``: one JSON object per line, the last of type ``result`` carrying the status,
    the summary, the model and the usage. Never raises: whatever cannot be read is skipped."""
    out = FreehandStream()
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or not isinstance(ev.get("type"), str):
            continue
        out.events += 1
        kind = ev["type"]
        if kind == "result":
            out.result = ev
        elif kind == "session" and isinstance(ev.get("id"), str):
            out.session = ev["id"]
        elif kind in ("error", "retry") and isinstance(ev.get("reason") or ev.get("message"), str) and len(out.errors) < 5:
            out.errors.append(str(ev.get("reason") or ev.get("message"))[:300])
    return out


def from_freehand(raw: dict | None) -> dict | None:
    """The project's token shape from Freehand's ``usage``, or ``None`` when it cannot be stated honestly.

    ``None`` when input or output is missing, when no model call is counted or both are zero (nothing ran), or when more
    input is reported as cached and cache-written than as input in total (the numbers contradict each other). The OpenAI
    Responses API reports ``input_tokens`` including the cached ones (Freehand prices ``input - cached - written`` as plain
    input), so the shape subtracts them, as for Codex. Only that API is qualified; the figures of another provider are taken
    the same way and are unverified. Freehand's own ``cost_usd`` is a list-price estimate from its built-in table and is not
    used: cost comes only from the prices in the routing policy."""
    if not isinstance(raw, dict):
        return None
    total_in, out = count(raw.get("input_tokens")), count(raw.get("output_tokens"))
    if total_in is None or out is None or (total_in == 0 and out == 0):
        return None
    cached, written = count(raw.get("cached_tokens")), count(raw.get("cache_write_tokens"))
    if cached is None:
        return {INPUT: total_in, OUTPUT: out}
    if cached + (written or 0) > total_in:
        return None
    shape = {INPUT: total_in - cached - (written or 0), OUTPUT: out, CACHED: cached}
    if written:
        shape[CACHE_WRITE] = written
    return shape


def from_claude(raw: dict | None) -> dict | None:
    """The Claude executor's ``usage`` keys that are valid counts, or ``None`` when there are none."""
    if not isinstance(raw, dict):
        return None
    got = {k: n for k in USAGE_KEYS if (n := count(raw.get(k))) is not None}
    return got or None


def normalise(details: dict | None) -> dict | None:
    """The token shape of an executor result's ``details`` (``usage`` as both executors record it), or ``None``."""
    if not isinstance(details, dict):
        return None
    return from_claude(details.get("usage") if isinstance(details.get("usage"), dict) else None)


# ------------------------------------------------------------------------------------------------------- prices

@dataclass(frozen=True)
class Price:
    """Price per million tokens, in the policy's currency."""
    input: float
    output: float
    cached_input: float


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


PRICE_FIELDS = {"input_per_million": "input", "output_per_million": "output", "cached_input_per_million": "cached_input"}


def parse_pricing(raw, providers: set[str], problems: list[str]) -> tuple[str, dict[str, Price]]:
    """Validate the optional ``pricing`` section of a routing policy. Returns (currency, {"provider/model": Price}).

    The section is ``{"currency": "USD", "models": {"<provider>/<model>": {input_per_million, cached_input_per_million,
    output_per_million}}}``. Every price is stated by the maintainer; nothing here supplies a default."""
    if raw is None:
        return "USD", {}
    if not isinstance(raw, dict):
        problems.append("pricing must be an object with `models` (and optionally `currency`)")
        return "USD", {}
    for k in raw:
        if k not in ("currency", "models", "note"):
            problems.append(f"pricing: unknown key {k!r}")
    cur = raw.get("currency", "USD")
    if not (isinstance(cur, str) and cur.isalpha() and cur.isascii() and 2 <= len(cur) <= 5):
        problems.append("pricing.currency must be a currency code such as USD or ZAR")
        cur = "USD"
    models = raw.get("models")
    if not isinstance(models, dict) or not models:
        problems.append("pricing.models must be a non-empty object, one entry per `provider/model`")
        return cur.upper(), {}
    out: dict[str, Price] = {}
    for name, entry in models.items():
        where = f"pricing.models.{name}"
        provider, _, model = str(name).partition("/")
        if not model or provider not in providers:
            problems.append(f"{where}: the key must be `<provider>/<model>` with a provider named in `providers` "
                            "(use `<provider>/default` for the CLI's own default model)")
            continue
        if not isinstance(entry, dict):
            problems.append(f"{where} must be an object with {', '.join(PRICE_FIELDS)}")
            continue
        for k in entry:
            if k not in PRICE_FIELDS and k != "note":
                problems.append(f"{where}: unknown key {k!r}")
        missing = [k for k in PRICE_FIELDS if k not in entry]
        if missing:
            problems.append(f"{where}: missing {', '.join(missing)} (every price is stated, none is assumed)")
            continue
        bad = [k for k in PRICE_FIELDS if not _number(entry[k])]
        if bad:
            problems.append(f"{where}: {', '.join(bad)} must be a number that is not negative")
            continue
        out[str(name)] = Price(float(entry["input_per_million"]), float(entry["output_per_million"]),
                               float(entry["cached_input_per_million"]))
    return cur.upper(), out


def estimate_cost(pricing: dict[str, Price] | None, provider: str | None, models: list[str | None], usage: dict | None) -> float | None:
    """Estimated cost of one run, or ``None`` when it cannot be stated: no prices configured, no price for the model, or
    token figures that are missing. Cache writes are priced as input (the policy carries no separate price for them)."""
    if not pricing or not provider or not usage:
        return None
    price = next((pricing[f"{provider}/{m}"] for m in models if m and f"{provider}/{m}" in pricing), None)
    if price is None:
        return None
    inp, out, cached = usage.get(INPUT), usage.get(OUTPUT), usage.get(CACHED)
    if inp is None or out is None or cached is None:
        return None
    fresh = inp + (usage.get(CACHE_WRITE) or 0)
    return (fresh * price.input + cached * price.cached_input + out * price.output) / 1_000_000


# ------------------------------------------------------------------------------------------------------ the facts

@dataclass
class RunFacts:
    """One run of one role on one issue: what the job summary and the comments report."""
    key: str
    role: str                                # implementer | scenario_author | diagnoser
    attempt: int
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    runner: str | None = None                # self-hosted | github-hosted
    elapsed_s: float | None = None
    usage: dict | None = None                # the project's token shape, or None: unavailable
    outcome: str | None = None
    cost: float | None = None                # estimated, only with prices in the routing policy


def make_facts(result, *, key: str, role: str, attempt: int, route=None, runner: str | None = None,
               pricing: dict[str, Price] | None = None, outcome: str | None = None) -> RunFacts:
    """Facts of an executor ``result`` (a :class:`~darkfactory.executor.RunResult`) that ran on ``route`` (or none)."""
    details = result.details if isinstance(getattr(result, "details", None), dict) else {}
    provider = (getattr(route, "provider", None) if route is not None else None) or details.get("provider")
    requested = (getattr(route, "model_name", None) if route is not None else None) or details.get("model")
    observed = details.get("observed_model") if isinstance(details.get("observed_model"), str) else None
    usage = normalise(details)
    effort = (getattr(route, "effort", None) if route is not None else None) or details.get("effort")
    elapsed = getattr(result, "elapsed_s", None)
    return RunFacts(key, role, attempt, provider, observed or requested, effort, runner,
                    float(elapsed) if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) else None, usage, outcome,
                    estimate_cost(pricing, provider, [requested, observed], usage))


# ------------------------------------------------------------------------------------------------------ rendering

def fmt_int(n: int | None) -> str:
    return UNAVAILABLE if n is None else f"{n:,}"


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return UNAVAILABLE
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m {s:02d}s" if h else (f"{m}m {s:02d}s" if m else f"{s}s")


def fmt_money(value: float | None, currency: str = "USD") -> str:
    if value is None:
        return UNAVAILABLE
    return f"${value:,.4f}" if currency == "USD" else f"{value:,.4f} {currency}"


def columns(u: dict | None) -> tuple[int | None, int | None, int | None]:
    """(input, cached input, output) of a usage: the input column holds fresh input plus cache writes."""
    if not u or u.get(INPUT) is None:
        return None, (u or {}).get(CACHED), (u or {}).get(OUTPUT)
    return u[INPUT] + (u.get(CACHE_WRITE) or 0), u.get(CACHED), u.get(OUTPUT)


@dataclass
class Totals:
    runs: int
    elapsed_s: float | None
    elapsed_n: int
    input: int | None
    input_n: int
    cached: int | None
    cached_n: int
    output: int | None
    output_n: int
    cost: float | None
    cost_n: int


def totals(runs: list[RunFacts]) -> Totals:
    def total(values):
        got = [v for v in values if v is not None]
        return (sum(got) if got else None), len(got)
    cols = [columns(r.usage) for r in runs]
    el, el_n = total([r.elapsed_s for r in runs])
    i, i_n = total([c[0] for c in cols])
    c, c_n = total([c[1] for c in cols])
    o, o_n = total([c[2] for c in cols])
    k, k_n = total([r.cost for r in runs])
    return Totals(len(runs), el, el_n, i, i_n, c, c_n, o, o_n, k, k_n)


def _of(text: str, got: int, n: int) -> str:
    return text if text == UNAVAILABLE or got == n else f"{text} ({got} of {n} runs report it)"


def has_prices(pricing: dict[str, Price] | None) -> bool:
    return bool(pricing)


def totals_line(runs: list[RunFacts], pricing: dict[str, Price] | None = None, currency: str = "USD") -> str:
    """One line for the board status comment: the run totals."""
    t = totals(runs)
    if not t.runs:
        return "**Run totals:** no subagent ran in this run."
    parts = [f"{t.runs} subagent run{'s' if t.runs != 1 else ''}",
             f"tokens: input {_of(fmt_int(t.input), t.input_n, t.runs)}, cached input {_of(fmt_int(t.cached), t.cached_n, t.runs)}, "
             f"output {_of(fmt_int(t.output), t.output_n, t.runs)}",
             f"duration {_of(fmt_duration(t.elapsed_s), t.elapsed_n, t.runs)}"]
    if has_prices(pricing):
        parts.append(f"estimated cost {_of(fmt_money(t.cost, currency), t.cost_n, t.runs)}")
    return "**Run totals:** " + "; ".join(parts) + "."


def run_line(f: RunFacts | None, pricing: dict[str, Price] | None = None, currency: str = "USD") -> str:
    """One line for a delivery or run-end comment: who ran, on what, for how long and for how many tokens."""
    if f is None:
        return ""
    inp, cached, out = columns(f.usage)
    who = ((f"{f.provider or UNAVAILABLE}/{f.model or UNAVAILABLE}" if (f.provider or f.model) else "executor without a routing policy")
           + (f", effort {f.effort}" if f.effort else ""))
    tokens = (f"input {fmt_int(inp)}, cached input {fmt_int(cached)}, output {fmt_int(out)}"
              if f.usage else UNAVAILABLE)
    line = f"**Run:** {f.role} {who}, attempt {f.attempt}, tokens: {tokens}, duration {fmt_duration(f.elapsed_s)}"
    if has_prices(pricing):
        line += f", estimated cost {fmt_money(f.cost, currency)}"
    return line + "."


def _cell(value) -> str:
    text = " ".join(str(value).split()) if value not in (None, "") else "-"
    return text.replace("|", "\\|")


def render_table(runs: list[RunFacts], pricing: dict[str, Price] | None = None, currency: str = "USD") -> list[str]:
    """The per-run table for the job summary: one row per run, a totals row, a cost column only with prices configured.

    A figure that no run reported reads ``unavailable``; a total that only some runs reported says how many."""
    priced = has_prices(pricing)
    head = ["Issue", "Role", "Provider", "Model", "Effort", "Attempt", "Input", "Cached input", "Output", "Duration", "Runner",
            "Outcome"] + (["Estimated cost"] if priced else [])
    rows: list[list] = []
    for r in runs:
        inp, cached, out = columns(r.usage)
        rows.append([r.key, r.role, r.provider, r.model, r.effort, r.attempt, fmt_int(inp), fmt_int(cached), fmt_int(out),
                     fmt_duration(r.elapsed_s), r.runner, r.outcome] + ([fmt_money(r.cost, currency)] if priced else []))
    if not runs:
        rows.append(["(no subagent ran in this run)"] + ["-"] * (len(head) - 1))
    t = totals(runs)
    rows.append(["**Total**", f"{t.runs} run{'s' if t.runs != 1 else ''}", "", "", "", "",
                 _of(fmt_int(t.input), t.input_n, t.runs) if t.runs else "-",
                 _of(fmt_int(t.cached), t.cached_n, t.runs) if t.runs else "-",
                 _of(fmt_int(t.output), t.output_n, t.runs) if t.runs else "-",
                 _of(fmt_duration(t.elapsed_s), t.elapsed_n, t.runs) if t.runs else "-", "", ""]
                + ([_of(fmt_money(t.cost, currency), t.cost_n, t.runs) if t.runs else "-"] if priced else []))
    lines = ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return lines


def render_summary(runs: list[RunFacts], pricing: dict[str, Price] | None = None, currency: str = "USD") -> str:
    """The Markdown section appended to ``$GITHUB_STEP_SUMMARY``."""
    notes = ["Input is the input that was not served from the prompt cache; cached input is the part that was. A figure a CLI did "
             "not report reads `unavailable`, never 0."]
    if has_prices(pricing):
        notes.append(f"Estimated cost is calculated from the prices in the routing policy ({currency}); a run whose model has no price reads `unavailable`.")
    else:
        notes.append("No prices are configured in the routing policy, so no cost is shown.")
    return "\n".join(["## Models, tokens and time", "", *render_table(runs, pricing, currency), "", " ".join(notes), ""])


class RunLog:
    """The runs of one orchestrator process, with the prices and the runner kind they are reported under.

    ``add`` is safe to call from the threads that run issues side by side. The orchestrator owns one; the drive reads it for
    the job summary and the board status comment."""

    def __init__(self, pricing: dict[str, Price] | None = None, currency: str = "USD", runner: str | None = None):
        self.pricing, self.currency, self.runner = dict(pricing or {}), currency, runner
        self.runs: list[RunFacts] = []
        self._lock = threading.Lock()

    def add(self, result, *, key: str, role: str, attempt: int, route=None, outcome: str | None = None) -> RunFacts:
        facts = make_facts(result, key=key, role=role, attempt=attempt, route=route, runner=self.runner, pricing=self.pricing,
                           outcome=outcome)
        with self._lock:
            self.runs.append(facts)
        return facts

    def snapshot(self) -> list[RunFacts]:
        with self._lock:
            return list(self.runs)

    def line(self, facts: RunFacts | None) -> str:
        return run_line(facts, self.pricing, self.currency)

    def totals_line(self) -> str:
        return totals_line(self.snapshot(), self.pricing, self.currency)

    def summary(self) -> str:
        return render_summary(self.snapshot(), self.pricing, self.currency)


__all__ = ["RunLog", "UNAVAILABLE", "Price", "RunFacts", "CodexStream", "parse_codex_events", "from_codex", "from_claude", "normalise",
           "FreehandStream", "parse_freehand_events", "from_freehand",
           "parse_pricing", "estimate_cost", "make_facts", "render_table", "render_summary", "totals_line", "run_line"]

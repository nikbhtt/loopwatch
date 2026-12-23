"""Loop, waste and budget checks for one agent run."""
from __future__ import annotations

from dataclasses import asdict, dataclass

from .traces import Run, Step

SEV = ["info", "low", "medium", "high", "critical"]


@dataclass
class Budget:
    max_steps: int = 40
    max_tool_calls: int = 25
    max_tokens: int = 200_000
    max_cost: float = 2.0
    max_seconds: float = 600
    repeat_limit: int = 3          # identical tool calls before LW01
    cycle_repeats: int = 3         # cycles of an A,B(,C) pattern before LW02
    stale_limit: int = 3           # consecutive identical outputs from one tool
    error_streak: int = 3          # consecutive errors from one tool
    context_growth: float = 4.0    # last llm tokens_in / first llm tokens_in
    context_floor: int = 20_000    # ...and above this many tokens

    @classmethod
    def from_dict(cls, d: dict) -> "Budget":
        known = set(cls.__dataclass_fields__)
        bad = set(d) - known
        if bad:
            raise ValueError(f"unknown budget keys: {', '.join(sorted(bad))}")
        return cls(**d)


@dataclass
class Finding:
    id: str
    severity: str
    run_id: str
    step: int | None
    title: str
    detail: str
    wasted_tokens: int = 0

    def to_dict(self):
        return asdict(self)


def _tokens_from(run: Run, start_pos: int) -> int:
    return sum(s.tokens_in + s.tokens_out for s in run.steps[start_pos:])


def _pos(run: Run, step: Step) -> int:
    return run.steps.index(step)


def repeated_calls(run: Run, b: Budget) -> list[Finding]:
    seen: dict[str, list[Step]] = {}
    out = []
    for s in run.tool_steps:
        seen.setdefault(s.call_key, []).append(s)
    for key, steps in seen.items():
        if len(steps) >= b.repeat_limit:
            first_waste = steps[1]
            out.append(Finding(
                "LW01", "high", run.run_id, steps[b.repeat_limit - 1].index,
                f"Same call to {steps[0].tool} made {len(steps)} times",
                f"{key[:120]} at steps {', '.join(str(s.index) for s in steps)}",
                _tokens_from(run, _pos(run, first_waste))))
    return out


def ping_pong(run: Run, b: Budget) -> list[Finding]:
    """A repeating cycle of 2 or 3 different tool calls (A,B,A,B,... or A,B,C,A,B,C,...)."""
    keys = [s.call_key for s in run.tool_steps]
    tools = run.tool_steps
    for period in (2, 3):
        need = period * b.cycle_repeats
        for i in range(0, len(keys) - need + 1):
            window = keys[i:i + need]
            pattern = window[:period]
            if len(set(pattern)) < period:
                continue
            if all(window[j] == pattern[j % period] for j in range(need)):
                names = " -> ".join(t.tool or "?" for t in tools[i:i + period])
                f = Finding("LW02", "high", run.run_id, tools[i + need - 1].index,
                                f"Agent is cycling between {period} tool calls",
                                f"{names}, repeated {b.cycle_repeats}+ times from step {tools[i].index}",
                                _tokens_from(run, _pos(run, tools[i + period])))
                f._keys = set(pattern)
                return [f]
    return []


def stale_outputs(run: Run, b: Budget) -> list[Finding]:
    out = []
    streak: list[Step] = []
    for s in run.tool_steps:
        if s.error is None and streak and s.tool == streak[-1].tool and s.output_hash == streak[-1].output_hash \
                and s.call_key != streak[-1].call_key:
            streak.append(s)
        else:
            if len(streak) >= b.stale_limit:
                out.append(_stale(run, streak))
            streak = [s] if s.error is None else []
    if len(streak) >= b.stale_limit:
        out.append(_stale(run, streak))
    return out


def _stale(run: Run, streak: list[Step]) -> Finding:
    return Finding("LW03", "medium", run.run_id, streak[-1].index,
                   f"{streak[0].tool} returned the same result {len(streak)} times for different arguments",
                   "the agent keeps rephrasing the call but learns nothing new; stop or change strategy",
                   _tokens_from(run, _pos(run, streak[1])) - _tokens_from(run, _pos(run, streak[-1]) + 1))


def after_final(run: Run, b: Budget) -> list[Finding]:
    finals = [i for i, s in enumerate(run.steps) if s.type == "final"]
    out = []
    if finals and finals[0] < len(run.steps) - 1:
        extra = run.steps[finals[0] + 1:]
        kinds = sorted({s.tool or s.type for s in extra})
        out.append(Finding("LW04", "high", run.run_id, extra[0].index,
                           f"{len(extra)} steps ran after the final answer",
                           f"after step {run.steps[finals[0]].index}: {', '.join(kinds)}",
                           _tokens_from(run, finals[0] + 1)))
    if not finals:
        out.append(Finding("LW08", "medium", run.run_id, run.steps[-1].index if run.steps else None,
                           "Run ended without a final answer",
                           f"last step: {run.steps[-1].type if run.steps else 'none'}"))
    return out


def error_storms(run: Run, b: Budget) -> list[Finding]:
    out, streak = [], []
    for s in run.tool_steps + [None]:
        if s is not None and s.error and streak and s.tool == streak[-1].tool:
            streak.append(s)
            continue
        if len(streak) >= b.error_streak:
            out.append(Finding("LW07", "medium", run.run_id, streak[-1].index,
                               f"{streak[0].tool} failed {len(streak)} times in a row",
                               f"last error: {streak[-1].error[:120]}",
                               _tokens_from(run, _pos(run, streak[1])) - (
                                   _tokens_from(run, _pos(run, streak[-1]) + 1))))
        streak = [s] if s is not None and s.error else []
    return out


def budgets(run: Run, b: Budget) -> list[Finding]:
    out = []
    checks = [("steps", len(run.steps), b.max_steps), ("tool calls", len(run.tool_steps), b.max_tool_calls),
              ("tokens", run.tokens, b.max_tokens), ("cost", run.cost, b.max_cost)]
    if run.duration is not None:
        checks.append(("seconds", round(run.duration, 1), b.max_seconds))
    for name, value, limit in checks:
        if value > limit:
            sev = "critical" if value > 2 * limit else "high"
            step, wasted = _crossing(run, name, limit)
            out.append(Finding("LW05", sev, run.run_id, step, f"Budget exceeded: {name}",
                               f"{value} > {limit}" + ("" if step is None else f" (crossed at step {step})"),
                               wasted))
    llm = [s for s in run.steps if s.type in ("llm", "final") and s.tokens_in]
    if len(llm) >= 3:
        first, last = llm[0].tokens_in, llm[-1].tokens_in
        if last >= b.context_floor and last >= b.context_growth * first:
            out.append(Finding("LW06", "medium", run.run_id, llm[-1].index, "Context keeps growing",
                               f"prompt tokens {first} -> {last} ({last / first:.1f}x); summarise or trim tool output"))
    return out


def _crossing(run: Run, name: str, limit: float) -> tuple[int | None, int]:
    """The step where a budget was first crossed, and the tokens spent from there on."""
    acc = 0.0
    t0 = next((s.ts for s in run.steps if s.ts is not None), None)
    for pos, s in enumerate(run.steps):
        if name == "steps":
            acc = pos + 1
        elif name == "tool calls":
            acc += s.type == "tool"
        elif name == "tokens":
            acc += s.tokens_in + s.tokens_out
        elif name == "cost":
            acc += s.cost
        elif name == "seconds" and s.ts is not None and t0 is not None:
            acc = s.ts - t0
        if acc > limit:
            return s.index, _tokens_from(run, pos + 1)
    return None, 0


ALL = [repeated_calls, ping_pong, stale_outputs, after_final, error_storms, budgets]


def check_run(run: Run, b: Budget | None = None) -> list[Finding]:
    b = b or Budget()
    found = [f for fn in ALL for f in fn(run, b)]
    # A ping-pong cycle already explains the repeated calls inside it.
    cycled = set().union(*[getattr(f, "_keys", set()) for f in found if f.id == "LW02"])
    found = [f for f in found if not (f.id == "LW01" and f.detail.split(" at steps")[0] in
                                      {k[:120] for k in cycled})]
    return sorted(found, key=lambda f: (-SEV.index(f.severity), f.step if f.step is not None else -1, f.id))

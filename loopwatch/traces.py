"""Load agent traces into a common step model.

Two inputs are understood:

* **steps JSONL** (one object per line): ``run_id``, ``type`` (``llm``, ``tool`` or ``final``),
  and optionally ``step``, ``tool``, ``args``, ``output``, ``error``, ``tokens_in``,
  ``tokens_out``, ``cost``, ``ts`` (epoch seconds or ISO 8601).
* **chat transcripts** (``.json``): an OpenAI-style message list, or ``{"run_id": ..., "messages": [...]}``,
  or a list of those. Assistant ``tool_calls`` become tool steps, tool messages fill their output,
  and an assistant message without tool calls is the final answer.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass
class Step:
    run_id: str
    index: int
    type: str  # llm | tool | final
    tool: str | None = None
    args: Any = None
    output: Any = None
    error: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost: float = 0.0
    ts: float | None = None
    line: int | None = None

    @property
    def call_key(self) -> str:
        return f"{self.tool}:{canonical(self.args)}"

    @property
    def output_hash(self) -> str:
        return hashlib.sha1(canonical(self.output).encode()).hexdigest()[:12]


@dataclass
class Run:
    run_id: str
    steps: list[Step] = field(default_factory=list)

    @property
    def tool_steps(self) -> list[Step]:
        return [s for s in self.steps if s.type == "tool"]

    @property
    def tokens(self) -> int:
        return sum(s.tokens_in + s.tokens_out for s in self.steps)

    @property
    def cost(self) -> float:
        return round(sum(s.cost for s in self.steps), 6)

    @property
    def duration(self) -> float | None:
        t = [s.ts for s in self.steps if s.ts is not None]
        return (max(t) - min(t)) if len(t) >= 2 else None


def canonical(v: Any) -> str:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return " ".join(v.split()).lower()
    return json.dumps(v, sort_keys=True, separators=(",", ":"), default=str)


def _ts(v) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()


class TraceError(ValueError):
    pass


def load_jsonl(path: Path) -> dict[str, Run]:
    runs: dict[str, Run] = {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError as e:
            raise TraceError(f"{path}:{n}: invalid JSON ({e})") from None
        if "run_id" not in d or d.get("type") not in ("llm", "tool", "final"):
            raise TraceError(f"{path}:{n}: needs run_id and type llm/tool/final")
        rid = str(d["run_id"])
        run = runs.setdefault(rid, Run(rid))
        usage = d.get("usage") or {}
        run.steps.append(Step(
            run_id=rid, index=int(d.get("step", len(run.steps))), type=d["type"], tool=d.get("tool"),
            args=d.get("args"), output=d.get("output"), error=d.get("error"),
            tokens_in=int(d.get("tokens_in", usage.get("prompt_tokens", 0)) or 0),
            tokens_out=int(d.get("tokens_out", usage.get("completion_tokens", 0)) or 0),
            cost=float(d.get("cost", 0) or 0), ts=_ts(d.get("ts")), line=n))
    for run in runs.values():
        run.steps.sort(key=lambda s: s.index)
    return runs


def from_messages(run_id: str, messages: list[dict]) -> Run:
    run = Run(run_id)
    pending: dict[str, Step] = {}
    for m in messages:
        role = m.get("role")
        usage = m.get("usage") or {}
        if role == "assistant":
            calls = m.get("tool_calls") or []
            if calls:
                run.steps.append(Step(run_id, len(run.steps), "llm",
                                      tokens_in=int(usage.get("prompt_tokens", 0)),
                                      tokens_out=int(usage.get("completion_tokens", 0))))
                for c in calls:
                    fn = c.get("function", {})
                    s = Step(run_id, len(run.steps), "tool", tool=fn.get("name"), args=fn.get("arguments"))
                    run.steps.append(s)
                    pending[c.get("id", str(len(pending)))] = s
            else:
                run.steps.append(Step(run_id, len(run.steps), "final", output=m.get("content"),
                                      tokens_in=int(usage.get("prompt_tokens", 0)),
                                      tokens_out=int(usage.get("completion_tokens", 0))))
        elif role == "tool":
            s = pending.pop(m.get("tool_call_id", ""), None)
            if s is not None:
                content = m.get("content")
                s.output = content
                if isinstance(content, str) and content.lower().startswith(("error", "exception")):
                    s.error = content[:200]
    return run


def load(path: str | Path) -> dict[str, Run]:
    path = Path(path)
    if path.suffix == ".jsonl":
        return load_jsonl(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = [data]
    if data and isinstance(data[0], dict) and "role" in data[0]:
        data = [{"run_id": path.stem, "messages": data}]
    runs = {}
    for i, d in enumerate(data):
        rid = str(d.get("run_id", f"{path.stem}-{i}"))
        runs[rid] = from_messages(rid, d.get("messages", []))
    return runs

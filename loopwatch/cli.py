"""loopwatch: find loops, runaway cost and post-answer steps in LLM agent traces."""
from __future__ import annotations

import argparse
import json
import sys

from .checks import SEV, Budget, check_run
from .traces import TraceError, load


def analyse(runs, budget):
    rows, findings = [], []
    for rid, run in runs.items():
        f = check_run(run, budget)
        findings += f
        wasted = min(max((x.wasted_tokens for x in f), default=0), run.tokens)
        worst = max((SEV.index(x.severity) for x in f), default=-1)
        rows.append({"run_id": rid, "steps": len(run.steps), "tool_calls": len(run.tool_steps),
                     "tokens": run.tokens, "cost": run.cost, "wasted_tokens": wasted,
                     "wasted_cost": round(run.cost * wasted / run.tokens, 4) if run.tokens else 0.0,
                     "status": SEV[worst] if worst >= 0 else "ok", "findings": sorted({x.id for x in f})})
    return rows, findings


def to_markdown(rows, findings) -> str:
    tot_tok = sum(r["tokens"] for r in rows)
    waste = sum(r["wasted_tokens"] for r in rows)
    cost = sum(r["cost"] for r in rows)
    wcost = sum(r["wasted_cost"] for r in rows)
    bad = sum(1 for r in rows if r["status"] != "ok")
    out = ["# Agent trace report", "",
           f"{len(rows)} runs, {bad} with findings. {tot_tok:,} tokens (${cost:.2f}); "
           f"**{waste:,} tokens (${wcost:.2f}, {100 * waste / tot_tok if tot_tok else 0:.0f}%) spent after a loop, a blown budget "
           f"or the final answer.**", "",
           "| Run | Steps | Tool calls | Tokens | Cost | Wasted tokens | Status | Findings |",
           "|---|---:|---:|---:|---:|---:|---|---|"]
    for r in rows:
        out.append(f"| {r['run_id']} | {r['steps']} | {r['tool_calls']} | {r['tokens']:,} | ${r['cost']:.3f} | "
                   f"{r['wasted_tokens']:,} | {r['status']} | {', '.join(r['findings']) or '-'} |")
    if findings:
        out += ["", "## Findings", "", "| ID | Severity | Run | Step | Finding | Detail |", "|---|---|---|---:|---|---|"]
        for f in findings:
            out.append(f"| {f.id} | {f.severity} | {f.run_id} | {'' if f.step is None else f.step} | {f.title} | "
                       f"{f.detail.replace('|', '/')} |")
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="loopwatch", description=__doc__)
    ap.add_argument("traces", nargs="+", help="steps .jsonl or chat transcript .json files")
    ap.add_argument("--budget", help="JSON file with budget overrides (see README)")
    ap.add_argument("--md")
    ap.add_argument("--json")
    ap.add_argument("--fail-on", choices=SEV + ["none"], default="high")
    a = ap.parse_args(argv)
    try:
        budget = Budget.from_dict(json.load(open(a.budget))) if a.budget else Budget()
        runs = {}
        for p in a.traces:
            for rid, run in load(p).items():
                if rid in runs:
                    raise TraceError(f"run_id {rid} appears in more than one file")
                runs[rid] = run
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    rows, findings = analyse(runs, budget)
    md = to_markdown(rows, findings)
    if a.md:
        open(a.md, "w", encoding="utf-8").write(md)
    if a.json:
        open(a.json, "w", encoding="utf-8").write(json.dumps(
            {"runs": rows, "findings": [f.to_dict() for f in findings]}, indent=2) + "\n")
    if not a.md and not a.json:
        print(md)
    if a.fail_on == "none":
        return 0
    return 1 if any(SEV.index(f.severity) >= SEV.index(a.fail_on) for f in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())

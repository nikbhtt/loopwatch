import json
import subprocess
import sys
from pathlib import Path

import pytest

from loopwatch.checks import Budget, check_run
from loopwatch.cli import main
from loopwatch.traces import Run, Step, TraceError, canonical, load

EX = Path(__file__).parent.parent / "examples"


def run_of(*steps):
    r = Run("r")
    for i, s in enumerate(steps):
        kind, *rest = s
        st = Step("r", i, kind, tokens_in=1000, tokens_out=100)
        if kind == "tool":
            st.tool, st.args = rest[0], rest[1]
            st.output = rest[2] if len(rest) > 2 else "ok"
            st.error = rest[3] if len(rest) > 3 else None
        r.steps.append(st)
    return r


def ids(run, **kw):
    return sorted({f.id for f in check_run(run, Budget(**kw))})


def test_canonical_args_ignore_formatting_and_key_order():
    assert canonical('{ "b": 1, "a": 2 }') == canonical({"a": 2, "b": 1})
    assert canonical("Search  KB ") == canonical("search kb")


def test_healthy_run_is_clean():
    r = run_of(("tool", "search", {"q": "x"}, ["A"]), ("tool", "read", {"id": "A"}, "text"), ("final",))
    assert check_run(r) == []


def test_repeated_identical_calls_and_wasted_tokens():
    r = run_of(*[("tool", "search", {"q": "x"}, [])] * 4, ("final",))
    [f] = check_run(r)
    assert (f.id, f.severity) == ("LW01", "high")
    assert f.wasted_tokens == 4 * 1100  # everything from the second call on
    assert ids(run_of(*[("tool", "search", {"q": "x"}, [])] * 2, ("final",))) == []


def test_ping_pong_replaces_repeat_finding():
    pair = [("tool", "search", {"q": "sso"}, ["K"]), ("tool", "read", {"id": "K"}, "text")]
    r = run_of(*(pair * 3), ("final",))
    assert ids(r) == ["LW02"]
    tri = [("tool", "a", 1, "x"), ("tool", "b", 2, "y"), ("tool", "c", 3, "z")]
    assert ids(run_of(*(tri * 3), ("final",))) == ["LW02"]
    # an unrelated repeated call alongside the cycle is still reported
    extra = [("tool", "lookup", {"id": 9}, "v")] * 3
    assert ids(run_of(*(pair * 3), *extra, ("final",))) == ["LW01", "LW02"]


def test_reworded_calls_with_same_result_are_stale():
    r = run_of(("tool", "search", {"q": "acme plan"}, []), ("tool", "search", {"q": "acme subscription"}, []),
               ("tool", "search", {"q": "plan for acme"}, []), ("final",))
    assert ids(r) == ["LW03"]
    varied = run_of(("tool", "search", {"q": "a"}, [1]), ("tool", "search", {"q": "b"}, [2]),
                    ("tool", "search", {"q": "c"}, [3]), ("final",))
    assert ids(varied) == []


def test_steps_after_final_and_missing_final():
    r = run_of(("tool", "s", 1), ("final",), ("tool", "send_email", {"to": "x"}))
    [f] = check_run(r)
    assert f.id == "LW04" and "send_email" in f.detail and f.wasted_tokens == 1100
    assert ids(run_of(("tool", "s", 1))) == ["LW08"]


def test_error_storm():
    errs = [("tool", "crm", {"try": i}, None, "Error 503") for i in range(3)]
    assert ids(run_of(*errs, ("final",))) == ["LW07"]
    assert ids(run_of(*errs[:2], ("final",))) == []


def test_budgets_and_context_growth():
    r = run_of(*[("tool", "read", {"id": i}, i) for i in range(6)], ("final",))
    fs = check_run(r, Budget(max_tool_calls=2, max_tokens=3000))
    by = {f.title: f for f in fs}
    assert by["Budget exceeded: tool calls"].severity == "critical"  # 6 > 2 * 2
    assert by["Budget exceeded: tokens"].step == 2 and by["Budget exceeded: tokens"].wasted_tokens == 4 * 1100
    g = Run("g")
    for i, t in enumerate([2000, 9000, 30000]):
        g.steps.append(Step("g", i, "llm" if i < 2 else "final", tokens_in=t))
    assert ids(g) == ["LW06"]
    with pytest.raises(ValueError):
        Budget.from_dict({"max_stepz": 3})


def test_chat_transcript_loader(tmp_path):
    runs = load(EX / "transcript.json")
    run = runs["chat-weather"]
    assert [s.type for s in run.steps].count("tool") == 3 and run.steps[-1].type == "final"
    assert run.tool_steps[0].error.startswith("Error")
    assert ids(run) == ["LW01", "LW07"]  # same call 3 times despite different JSON spacing
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"run_id": "x", "type": "thinking"}\n')
    with pytest.raises(TraceError):
        load(bad)


def test_example_traces_end_to_end(tmp_path):
    subprocess.run([sys.executable, str(EX / "make_traces.py")], check=True, capture_output=True)
    out = tmp_path / "r.json"
    assert main([str(EX / "traces.jsonl"), "--json", str(out)]) == 1
    rows = {r["run_id"]: r for r in json.loads(out.read_text())["runs"]}
    assert [rows[f"run-0{i}"]["status"] for i in (1, 2, 3)] == ["ok"] * 3
    expect = {"run-04-repeat-search": "LW01", "run-05-ping-pong": "LW02", "run-06-after-final": "LW04",
              "run-07-error-storm": "LW07", "run-08-runaway": "LW05"}
    for rid, fid in expect.items():
        assert fid in rows[rid]["findings"], rid
        assert rows[rid]["wasted_tokens"] > 0
    budget = tmp_path / "b.json"
    budget.write_text(json.dumps({"max_tokens": 10_000_000, "max_cost": 100, "max_steps": 100, "max_tool_calls": 100}))
    assert main([str(EX / "traces.jsonl"), "--budget", str(budget), "--fail-on", "critical",
                 "--md", str(tmp_path / "r.md")]) == 0
    assert main([str(tmp_path / "missing.jsonl")]) == 2

# loopwatch

[![CI](https://github.com/nikbhtt/loopwatch/actions/workflows/ci.yml/badge.svg)](https://github.com/nikbhtt/loopwatch/actions/workflows/ci.yml)

**Find the agent runs that burned tokens going in circles.** loopwatch reads LLM agent traces and flags:
- the same tool call made again and again;
- two or three tools called in a cycle;
- reworded calls that keep getting the same result;
- tools that keep failing;
- work done after the final answer;
- runs that blow their step, token, cost or time budget.

For each run it estimates how many tokens, and how much money, were spent after things went wrong.

## Checks

| ID | Severity | Finding |
|---|---|---|
| LW01 | high | The same tool called with the same arguments 3+ times. Arguments are compared as canonical JSON, so spacing and key order don't hide a repeat. |
| LW02 | high | A cycle of 2 or 3 different calls (`search -> read -> search -> read ...`) repeated 3+ times. |
| LW03 | medium | One tool returns the same result 3+ times for *different* arguments: the agent keeps rephrasing and learns nothing new. |
| LW04 | high | Steps after the final answer, such as a ticket created or an email sent after the agent already answered. |
| LW05 | high / critical | A budget exceeded: steps, tool calls, tokens, cost or wall time. It's critical above twice the limit, and the report shows the step where the budget was crossed. |
| LW06 | medium | The context keeps growing: the prompt is 4x its starting size and over 20k tokens. Summarise or trim the tool output. |
| LW07 | medium | A tool fails 3+ times in a row. That calls for a circuit breaker, not more retries. |
| LW08 | medium | The run ended without a final answer. |

"Wasted tokens" is the number of tokens spent after the first sign of trouble in a run. For example, everything after the second identical call, or everything after the budget was crossed. Treat it as an estimate of how much a guard would have saved, not an exact bill.

## Input

**Steps JSONL**: one line per step. Any agent framework can write this with a callback.

```json
{"run_id": "r1", "step": 3, "type": "tool", "tool": "search_kb", "args": {"query": "sso"}, "output": ["KB-330"], "tokens_in": 0, "tokens_out": 0, "cost": 0, "ts": 1766400010}
{"run_id": "r1", "step": 4, "type": "llm", "tokens_in": 5200, "tokens_out": 140, "cost": 0.0177}
{"run_id": "r1", "step": 5, "type": "final", "output": "..."}
```

- `type` is `llm`, `tool` or `final`.
- `error` marks a failed tool call.
- `usage.prompt_tokens` and `usage.completion_tokens` are accepted in place of `tokens_in` and `tokens_out`.

**Chat transcripts** (`.json`): an OpenAI-style message list, `{"run_id", "messages"}`, or a list of those.
- Assistant `tool_calls` become tool steps.
- Tool messages fill in their output. Output starting with "Error" counts as a failure.
- An assistant message without tool calls is the final answer.

## Use

```bash
pip install -e .
loopwatch traces.jsonl                                  # Markdown report to stdout
loopwatch runs/*.jsonl chats/*.json --md report.md --json report.json
loopwatch traces.jsonl --budget budget.json --fail-on critical
```

`budget.json` overrides any of these defaults:

```json
{"max_steps": 40, "max_tool_calls": 25, "max_tokens": 200000, "max_cost": 2.0, "max_seconds": 600,
 "repeat_limit": 3, "cycle_repeats": 3, "stale_limit": 3, "error_streak": 3,
 "context_growth": 4.0, "context_floor": 20000}
```

Exit codes:
- `1`: a finding at or above `--fail-on` (default `high`);
- `0`: nothing at that level;
- `2`: bad input.

Run it in CI over traces from an eval suite, or nightly over production samples.

## Example

[examples/make_traces.py](examples/make_traces.py) writes 8 **synthetic** runs of a support agent, with illustrative prices:
- 3 healthy runs;
- a repeated search;
- a search/read ping-pong;
- a run that creates a ticket and sends an email after answering;
- a broken CRM tool followed by reworded empty searches with no answer;
- a 30-article crawl.

[examples/transcript.json](examples/transcript.json) is a chat transcript that retries a failing weather tool.

[examples/report.md](examples/report.md) shows the result:
- all 3 healthy runs come out clean;
- the other 6 are flagged;
- about 90% of the tokens were spent after a loop, a blown budget or the final answer.

Most of that waste comes from the runaway crawl.

## Tests

```bash
pip install -e ".[dev]" && pytest -q
```

The 10 tests cover:
- argument canonicalisation;
- every check, including the boundary where it does not fire;
- 2- and 3-call cycles, and keeping an unrelated repeat alongside a cycle;
- budget crossing points and wasted-token counts;
- the chat transcript loader and bad input;
- the example traces end to end through the CLI.

MIT licensed. Pure standard library, no dependencies.

"""Write examples/traces.jsonl: 8 synthetic runs of a research-and-answer support agent.

Prices are illustrative ($3 per 1M input tokens, $15 per 1M output tokens).
"""
import json
from pathlib import Path

T0 = 1_766_400_000  # fixed start time so the file is reproducible


class R:
    def __init__(self, rid):
        self.rid, self.steps, self.ctx, self.t = rid, [], 1800, T0

    def _add(self, d, tin=0, tout=0, secs=2.0):
        self.t += secs
        d.update(run_id=self.rid, step=len(self.steps), ts=self.t, tokens_in=tin, tokens_out=tout,
                 cost=round(tin * 3e-6 + tout * 15e-6, 6))
        self.steps.append(d)

    def llm(self, out=120):
        self._add({"type": "llm"}, self.ctx, out)
        self.ctx += out

    def tool(self, name, args, output=None, error=None, grow=600):
        self.llm()
        d = {"type": "tool", "tool": name, "args": args, "output": output}
        if error:
            d["error"] = error
        self._add(d, secs=1.0)
        self.ctx += grow

    def final(self, text="Here is the answer with sources."):
        self._add({"type": "final", "output": text}, self.ctx, 250)


def healthy(rid, q):
    r = R(rid)
    r.tool("search_kb", {"query": q}, ["KB-101", "KB-204"])
    r.tool("read_article", {"id": "KB-101"}, "Reset steps ...")
    r.final()
    return r


runs = [healthy("run-01", "reset 2fa"), healthy("run-02", "refund window"), healthy("run-03", "export invoices")]

r = R("run-04-repeat-search")  # same search over and over
for _ in range(5):
    r.tool("search_kb", {"query": "change billing email"}, [])
r.final("I could not find this.")
runs.append(r)

r = R("run-05-ping-pong")  # search -> read -> search -> read on the same pair
r.tool("search_kb", {"query": "sso setup okta"}, ["KB-330"])
for _ in range(4):
    r.tool("read_article", {"id": "KB-330"}, "SSO overview ...", grow=1500)
    r.tool("search_kb", {"query": "sso setup okta"}, ["KB-330"])
r.final()
runs.append(r)

r = R("run-06-after-final")  # answers, then keeps going
r.tool("search_kb", {"query": "api rate limits"}, ["KB-050"])
r.final("Limits are 100 requests per minute.")
r.tool("create_ticket", {"title": "rate limits question"}, {"id": "T-9"})
r.tool("send_email", {"to": "customer", "body": "..."}, {"ok": True})
runs.append(r)

r = R("run-07-error-storm")  # a broken tool retried, then reworded queries with the same empty result
for i in range(4):
    r.tool("crm_lookup", {"account": "ACME", "try": i}, error="Error 503: upstream timeout")
for q in ["acme plan", "acme subscription plan", "plan for acme corp"]:
    r.tool("search_kb", {"query": q}, [])
runs.append(r)  # never answers

r = R("run-08-runaway")  # long crawl that blows the token budget
for i in range(30):
    r.tool("read_article", {"id": f"KB-{400 + i}"}, f"article {i} ...", grow=6000)
r.final()
runs.append(r)

out = Path(__file__).parent / "traces.jsonl"
with out.open("w") as f:
    for run in runs:
        for s in run.steps:
            f.write(json.dumps(s) + "\n")
print(f"wrote {sum(len(r.steps) for r in runs)} steps in {len(runs)} runs to {out}")

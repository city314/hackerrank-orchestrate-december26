"""Token and cost report for the run that produced output.csv -> code/evaluation/usage_report.md.

    python code/evaluation/usage_report.py

Counts every model call behind the submitted rows: the per-case planning calls (cached plans of the
rows whose source is a model) and the one-time media description pass (usage_media.jsonl). The
evaluator's judge calls, if any, are listed separately because they do not produce output.csv.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from campaigns.data import CACHE_ROOT, REPO_ROOT  # noqa: E402

TRACES = HERE.parent / "traces"
PROVIDER = {"claude": "Anthropic (Claude Code CLI `claude -p`, Pro subscription)",
            "gemini": "Google (Gemini API, free tier)",
            "deepseek": "OpenCode gateway (free model)"}


def provider(model: str) -> str:
    return next((v for k, v in PROVIDER.items() if k in model), "unknown")


def new() -> dict:
    return {"calls": 0, "in": 0, "out": 0, "cost": 0.0, "cost_known": True}


def add(t: dict, calls: int, i: int, o: int, cost: float | None) -> None:
    t["calls"] += calls
    t["in"] += i
    t["out"] += o
    if cost is None:
        t["cost_known"] = False
    else:
        t["cost"] += cost


def table(rows: dict, n_requests: int) -> list[str]:
    L = ["| Stage | Provider | Model | Calls | Input tokens | Output tokens | Total tokens | Avg tokens / request | "
         "Est. cost (USD) | Est. cost / request |", "|---|---|---|---|---|---|---|---|---|---|"]
    tot = new()
    for (stage, model), t in sorted(rows.items()):
        cost = f"{t['cost']:.4f}" if t["cost_known"] else "0 billed (free tier)"
        per = f"{t['cost'] / n_requests:.5f}" if t["cost_known"] else "0"
        L.append(f"| {stage} | {provider(model)} | `{model}` | {t['calls']} | {t['in']:,} | {t['out']:,} | "
                 f"{t['in'] + t['out']:,} | {(t['in'] + t['out']) / n_requests:,.0f} | {cost} | {per} |")
        add(tot, t["calls"], t["in"], t["out"], t["cost"])
    L.append(f"| **Total** | | | **{tot['calls']}** | **{tot['in']:,}** | **{tot['out']:,}** | "
             f"**{tot['in'] + tot['out']:,}** | **{(tot['in'] + tot['out']) / n_requests:,.0f}** | "
             f"**{tot['cost']:.4f}** | **{tot['cost'] / n_requests:.5f}** |")
    return L


def main() -> int:
    with open(REPO_ROOT / "output.csv", encoding="utf-8", newline="") as f:
        ids = [r["case_id"] for r in csv.DictReader(f)]
    n = len(ids)
    rows: dict = defaultdict(new)
    by_source: dict = defaultdict(int)
    reasoning = 0
    model_cases = 0
    for cid in ids:
        p = CACHE_ROOT / "plans" / "scored" / f"{cid}.json"
        tp = TRACES / f"{cid}.json"
        src = json.loads(tp.read_text(encoding="utf-8"))["source"] if tp.exists() else "deterministic"
        by_source[src] += 1
        if not src.startswith("model") or not p.exists():
            continue
        model_cases += 1
        for a in json.loads(p.read_text(encoding="utf-8")).get("attempts", []):
            u = a.get("usage") or {}
            add(rows[("planning (per case)", a.get("model") or "?")], u.get("calls", 0), u.get("input_tokens", 0),
                u.get("output_tokens", 0), u.get("cost", 0.0))
            reasoning += u.get("reasoning_tokens", 0)
    media_log = CACHE_ROOT / "usage_media.jsonl"
    if media_log.exists():
        for line in media_log.read_text(encoding="utf-8").splitlines():
            d = json.loads(line)
            m = d["model"]
            cost = d.get("cost_usd_equivalent")
            add(rows[("media description (one-time)", m)], 1, d.get("input_tokens") or 0, d.get("output_tokens") or 0,
                cost if cost is not None or "gemini" not in m else None)

    L = ["# Token usage and cost report", "",
         f"Run that produced the submitted `output.csv` ({n} scored requests). Generated "
         f"{datetime.now().strftime('%Y-%m-%d %H:%M')} by `code/evaluation/usage_report.py` from the per-call usage "
         "recorded in the plan cache and the media log.", "",
         "## Rows by source", ""]
    L += [f"- `{k}`: {v} rows" for k, v in sorted(by_source.items())]
    L += ["", f"Model-written rows: {model_cases}. The other rows are the verified deterministic plan "
          "(no model call). Per-request averages below divide by all "
          f"{n} requests in the run.", "",
          "## Calls behind output.csv (per model and overall)", ""]
    L += table(rows, n)
    L += ["", f"Output tokens include {reasoning:,} extended-thinking tokens from the planning calls.", "",
          "## How cost is estimated", "",
          "- **Claude Haiku** runs through the Claude Code CLI on a Pro subscription, so nothing is billed per call. "
          "The cost shown is the API-equivalent `total_cost_usd` the CLI reports for each call (it already counts "
          "prompt-cache reads and writes at their own rates). Input tokens above include cache reads and writes.",
          "- **Gemini** video descriptions used the free tier: $0 billed. No list-price estimate is added because "
          "the paid price for this model was not verified.",
          "- Media descriptions are made once per file and cached; rerunning the pipeline reuses them, as it reuses "
          "the cached per-case plans, so a rerun with the shipped cache makes no model calls.", ""]
    jl = HERE / "judge_usage.json"
    if jl.exists():
        jrows: dict = defaultdict(new)
        for b in json.loads(jl.read_text(encoding="utf-8")):
            u = b.get("usage") or {}
            add(jrows[("evaluator judge", b.get("model") or "?")], u.get("calls", 0), u.get("input_tokens", 0),
                u.get("output_tokens", 0), u.get("cost", 0.0))
        L += ["## Evaluator (not part of output.csv)", ""] + table(jrows, n) + [""]
    (HERE / "usage_report.md").write_text("\n".join(L) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(L))
    return 0


if __name__ == "__main__":
    sys.exit(main())

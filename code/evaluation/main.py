"""Evaluator: one verdict per scored case, from evidence retrieval to the final plan.

    python code/evaluation/main.py                      # deterministic review of all 500 rows
    python code/evaluation/main.py --judge 10           # + Claude judge on 10 cases (WARN cases first)
    python code/evaluation/main.py --samples            # calibrate on the 37 worked samples

Three layers per case:
  Evidence  - the trace shows the brief, scopes, performance and limits were retrieved; creative was
              inspected when the question is about creative; every cited source exists and was
              reported on or before as_of; funded pairs are backed by their own scope and delivery records.
  Reasoning - decision metrics match a recomputation from the cited records; analysed A/B tests exist and
              were reported by the cutoff; proposed tests carry a decision rule and, when the question asks
              about price or timing, cost / budget / deadline fields whose arithmetic is consistent.
  Decision  - allocations use eligible scopes, client ads, fundable pairs (primary confirmed, secondary limit
              met), respect ad-limit and scope caps and the budget, and unallocated = budget - allocations.
              A plan that funds different pairs than the deterministic default is flagged for review.
An optional Claude judge (a different model from the Haiku agent) reads question, plan and recomputed
evidence for a subset of cases and returns PASS / WARN / FAIL per dimension.
Writes code/evaluation/evaluation.md (+ evaluation.json with the details).
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent
sys.path.insert(0, str(CODE))

from campaigns.candidates import candidate_plan, qualifies  # noqa: E402
from campaigns.data import CACHE_ROOT, DATASET, REPO_ROOT, load  # noqa: E402
from campaigns.metrics import case_pairs  # noqa: E402
from campaigns.verify import parse_row, verify  # noqa: E402

TRACES = CODE / "traces"
CREATIVE_Q = re.compile(r"creative|video|image|photo|copy|headline|caption|timestamp|opening|scene|frame|shot|"
                        r"visual|artwork|logo|CTA|call to action", re.I)
TEST_Q = re.compile(r"\btest|a/b|experiment|compar", re.I)
PRICE_Q = re.compile(r"price|fee|cost of|costs? \$|quote", re.I)
DEADLINE_Q = re.compile(r"deadline|in time|before .*decid|by 20\d\d-|days?\b", re.I)
REQUIRED_TOOLS = ["get_request", "get_brief", "list_scopes", "query_performance", "get_ad_limits"]


def bucket(msg: str) -> str:
    if msg.startswith(("evidence", "text mentions")) or msg == "evidence_refs_json is empty":
        return "evidence"
    if msg.startswith(("decision_metrics", "comparison", "creative")):
        return "reasoning"
    return "decision"


def review_case(ds, row: dict, trace: dict | None) -> dict:
    cid = row["case_id"]
    req = ds.request(cid)
    as_of, q = req["as_of"], req["question"]
    plan, _ = parse_row(row)
    errors, warnings = verify(ds, row)
    found = {"evidence": [], "reasoning": [], "decision": []}
    notes = {"evidence": [], "reasoning": [], "decision": []}
    for e in errors:
        found[bucket(e)].append("ERROR " + e)
    for w in warnings:
        if not w.startswith("evidence") or "missing detail" not in w:
            notes[bucket(w)].append(w)

    # ---- Evidence: what the agent retrieved
    tools = [c.get("tool") for c in (trace or {}).get("tool_calls", [])]
    if trace is None:
        found["evidence"].append("ERROR no agent trace for this case")
    else:
        miss = [t for t in REQUIRED_TOOLS if t not in tools]
        if miss:
            found["evidence"].append(f"ERROR trace lacks {', '.join(miss)}")
        if CREATIVE_Q.search(q) and "inspect_creative" not in tools:
            notes["evidence"].append("question is about creative but no creative was inspected")
    cited = {e.get("source_id") for e in plan["evidence_refs_json"]}
    if cid not in cited:
        notes["evidence"].append("request id not cited")
    pairs = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in case_pairs(ds, cid)}
    for a in plan["allocations_json"]:
        k = (a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id"))
        m = pairs.get(k)
        if not m:
            continue
        if k[1] not in cited:
            found["evidence"].append(f"ERROR funded scope {k[1]} not cited")
        if not (set(m["_deliveries"]) | set(m["_outcome_reports"])) & cited:
            found["evidence"].append(f"ERROR funded pair {k} cites none of its deliveries or outcome reports")
        if not set(m["_secondary_reports"]) & cited and m["_secondary_reports"]:
            notes["evidence"].append(f"funded pair {k}: no secondary report cited")

    # ---- Reasoning: comparisons and creative claims
    for c in plan["comparisons_json"]:
        if c.get("status") == "analyzed":
            rows = ds.ab_by_comparison.get(c.get("comparison_id")) or []
            if rows and min(r["reported_on"] for r in rows) > as_of:
                found["reasoning"].append(f"ERROR {c['comparison_id']} reported after as_of")
            if len(c.get("varied") or []) > 1 and re.search(r"\bbecause of\b|\bcaused\b|\bdrove\b", c.get("finding") or "", re.I):
                notes["reasoning"].append(f"{c.get('comparison_id')}: credits one element while several varied")
        elif c.get("status") == "proposed":
            if PRICE_Q.search(q):
                for f in ("estimated_cost_usd", "available_for_test_usd", "fits_budget"):
                    if f not in c:
                        notes["reasoning"].append(f"proposed test: question names a price but {f} is missing")
                if isinstance(c.get("estimated_cost_usd"), (int, float)) and isinstance(c.get("available_for_test_usd"), (int, float)) \
                        and isinstance(c.get("fits_budget"), bool):
                    if c["fits_budget"] != (c["estimated_cost_usd"] <= c["available_for_test_usd"] + 1e-6):
                        found["reasoning"].append("ERROR proposed test: fits_budget disagrees with cost vs available")
                    if plan["unallocated_budget_usd"] is not None and abs(c["available_for_test_usd"] - plan["unallocated_budget_usd"]) > 0.011:
                        notes["reasoning"].append("proposed test: available_for_test_usd differs from the unallocated budget")
    if TEST_Q.search(q) and not plan["comparisons_json"]:
        notes["reasoning"].append("question asks about a test or comparison but comparisons_json is empty")
    if CREATIVE_Q.search(q) and not plan["creative_recommendations_json"] and not plan["comparisons_json"]:
        notes["reasoning"].append("question is about creative but there is no creative recommendation")

    # ---- Decision: against the deterministic default
    cand = candidate_plan(ds, cid)
    mine = {(a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id")) for a in plan["allocations_json"]}
    ref = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in cand["allocations"]}
    if mine != ref:
        notes["decision"].append(f"funds {sorted(mine - ref) or '-'} / drops {sorted(ref - mine) or '-'} "
                                 f"versus the default rule (check the reason in the rationale)")
    fundable = [k for k, m in pairs.items() if qualifies(m)[0]]
    total = sum(a.get("allocation_usd") or 0 for a in plan["allocations_json"])

    dims = {}
    for d in ("evidence", "reasoning", "decision"):
        dims[d] = "FAIL" if found[d] else ("WARN" if notes[d] else "PASS")
    verdict = "FAIL" if "FAIL" in dims.values() else ("WARN" if "WARN" in dims.values() else "PASS")
    return {"case_id": cid, "source": (trace or {}).get("source", "?"), "verdict": verdict, **dims,
            "problems": found, "notes": notes, "tools": tools,
            "summary": {"budget": req["budget_usd"], "allocated": round(total, 2),
                        "funded_pairs": len(mine), "fundable_pairs": len(fundable),
                        "comparisons": len(plan["comparisons_json"]),
                        "creative_recs": len(plan["creative_recommendations_json"]),
                        "evidence_refs": len(plan["evidence_refs_json"])}}


def reason_text(r: dict) -> str:
    msgs = [m for d in ("evidence", "reasoning", "decision") for m in r["problems"][d]]
    msgs += [m for d in ("evidence", "reasoning", "decision") for m in r["notes"][d]]
    if not msgs:
        s = r["summary"]
        return (f"Allocated ${s['allocated']:g} of ${s['budget']:g} to {s['funded_pairs']} pair(s) "
                f"({s['fundable_pairs']} fundable); metrics recompute, all {s['evidence_refs']} sources exist "
                f"and predate as_of; caps and secondary limit respected.")
    return "; ".join(msgs)[:600]


def steps_text(r: dict) -> str:
    t = Counter(r["tools"])
    parts = [f"{k}×{v}" if v > 1 else k for k, v in t.items() if k not in ("get_candidate_plan",)]
    parts.append("model plan → verifier" if r["source"].startswith("model") else "deterministic plan → verifier")
    return ", ".join(parts)


# --------------------------------------------------------------------------- Claude judge
JUDGE_PROMPT = """You are an independent reviewer of a marketing-analytics agent. For each case you get the
client request, the agent's plan, and metrics recomputed from the records available at the cutoff (as_of).
Judge three dimensions, each PASS, WARN or FAIL:
- evidence: the plan cites the right scopes, deliveries and reports, none dated after as_of.
- reasoning: metrics match the recomputation; creative and A/B claims follow from the evidence (credit one
  element only when the test isolates it); a proposed test answers the question and covers cost/timing if asked.
- decision: funds only eligible client ads whose primary metric is confirmed and whose secondary metric meets
  the limit, respects caps and budget, follows the objective, and leaves unsupported money unallocated.
Answer with JSON only: {"verdicts":[{"case_id":..., "evidence":..., "reasoning":..., "decision":...,
"verdict":..., "reason":"one or two sentences"}]}"""


def judge(ds, rows: dict, case_ids: list[str], model: str, batch: int, log: list) -> dict:
    from campaigns.runner import extract_json, run_claude
    prompt_file = CACHE_ROOT / "judge_prompt.md"
    prompt_file.parent.mkdir(parents=True, exist_ok=True)
    prompt_file.write_text(JUDGE_PROMPT, encoding="utf-8")
    out = {}
    for i in range(0, len(case_ids), batch):
        chunk = case_ids[i:i + batch]
        items = []
        for cid in chunk:
            req = ds.request(cid)
            plan, _ = parse_row(rows[cid])
            recomputed = [{k: v for k, v in m.items() if not k.startswith("_")} | {
                "eligible_scope": m["_scope"]["eligible"] == 1, "ad_source": m["_ad_source"],
                "ad_limit": m["_ad_limit"] and {"limit_id": m["_ad_limit"]["limit_id"],
                                                "max_spend_usd": m["_ad_limit"]["max_spend_usd"]}}
                for m in case_pairs(ds, cid)]
            scopes = [{"scope_id": s["scope_id"], "eligible": s["eligible"], "max_spend_usd": s["max_spend_usd"]}
                      for s in ds.scopes_by_case[cid]]
            items.append({"case_id": cid, "request": req, "scopes": scopes, "recomputed_metrics": recomputed,
                          "plan": plan})
        res = run_claude("Review these cases.", json.dumps(items, ensure_ascii=False, default=str), model=model,
                         timeout=600, system_prompt_file=prompt_file)
        log.append({"cases": chunk, "model": res["model"], "usage": res["usage"], "error": res["error"]})
        if res["error"]:
            print(f"judge batch {chunk[0]}..: {res['error']}", flush=True)
            if (res["error"] or {}).get("type") == "usage-limit":
                break
            continue
        d = extract_json(res["text"]) or {}
        for v in d.get("verdicts", []):
            if v.get("case_id") in chunk:
                out[v["case_id"]] = v
        print(f"judge batch {i // batch + 1}: {len(chunk)} cases", flush=True)
    return out


# --------------------------------------------------------------------------- calibration on samples
def calibrate(ds, plans_csv: Path) -> list[str]:
    with open(DATASET / "sample_output.csv", encoding="utf-8", newline="") as f:
        ref = {r["case_id"]: r for r in csv.DictReader(f)}
    with open(plans_csv, encoding="utf-8", newline="") as f:
        mine = {r["case_id"]: r for r in csv.DictReader(f)}
    lines, same, n, verdicts = [], 0, 0, Counter()
    for cid, r in ref.items():
        if cid not in mine:
            continue
        n += 1
        a = sorted((x["ad_variant_id"], x["scope"]["scope_id"], float(x["allocation_usd"]))
                   for x in json.loads(r["allocations_json"]))
        b = sorted((x["ad_variant_id"], x["scope"]["scope_id"], float(x["allocation_usd"]))
                   for x in json.loads(mine[cid]["allocations_json"]))
        same += a == b
        rv = review_case(ds, mine[cid], None)
        verdicts["FAIL" if any(rv["problems"][d] for d in ("reasoning", "decision")) else "OK"] += 1
    lines.append(f"- Agent sample run ({plans_csv.name}): allocations identical to the worked answer in {same}/{n} cases.")
    ref_rows = list(ref.values())
    ref_fail = sum(1 for r in ref_rows if verify(ds, r)[0])
    lines.append(f"- Reference answers through the same verifier: {len(ref_rows) - ref_fail}/{len(ref_rows)} with no hard error "
                 f"(the checks do not reject correct plans).")
    lines.append(f"- Agent sample plans with no reasoning/decision error: {verdicts['OK']}/{n}.")
    return lines


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plans", default=str(REPO_ROOT / "output.csv"))
    ap.add_argument("--judge", type=int, default=0, help="number of cases for the Claude judge")
    ap.add_argument("--judge-model", default="sonnet")
    ap.add_argument("--judge-batch", type=int, default=5)
    ap.add_argument("--keep-judge", action="store_true",
                    help="reuse the judge verdicts saved in evaluation.json instead of calling the judge again")
    ap.add_argument("--samples", default=str(CACHE_ROOT / "sample_run.csv"),
                    help="agent CSV for the 37 samples, used for calibration if it exists")
    ap.add_argument("--out", default=str(HERE / "evaluation.md"))
    a = ap.parse_args()

    ds = load()
    with open(a.plans, encoding="utf-8", newline="") as f:
        rows = {r["case_id"]: r for r in csv.DictReader(f)}
    results = []
    for cid in ds.requests:
        if cid not in rows:
            results.append({"case_id": cid, "source": "missing", "verdict": "FAIL", "evidence": "FAIL",
                            "reasoning": "FAIL", "decision": "FAIL", "problems": {"evidence": ["ERROR no row"],
                            "reasoning": [], "decision": []}, "notes": {"evidence": [], "reasoning": [], "decision": []},
                            "tools": [], "summary": {}})
            continue
        tp = TRACES / f"{cid}.json"
        trace = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else None
        results.append(review_case(ds, rows[cid], trace))

    judged, judge_log = {}, []
    if a.keep_judge and (HERE / "evaluation.json").exists():
        judged = json.loads((HERE / "evaluation.json").read_text(encoding="utf-8")).get("judge", {})
    elif a.judge:
        warn = [r["case_id"] for r in results if r["verdict"] != "PASS"]
        model_cases = [r["case_id"] for r in results if r["source"].startswith("model") and r["case_id"] not in warn]
        other = [r["case_id"] for r in results if r["case_id"] not in warn and r["case_id"] not in model_cases]
        rnd = random.Random(26)
        pick = warn[: a.judge]
        k = a.judge - len(pick)
        pick += rnd.sample(model_cases, min(len(model_cases), (k + 1) // 2))
        pick += rnd.sample(other, min(len(other), a.judge - len(pick)))
        judged = judge(ds, rows, pick, a.judge_model, a.judge_batch, judge_log)
        (HERE / "judge_usage.json").write_text(json.dumps(judge_log, indent=1, default=str), encoding="utf-8")

    cal = []
    if Path(a.samples).exists():
        cal = calibrate(ds, Path(a.samples))

    counts = Counter(r["verdict"] for r in results)
    by_src = Counter((r["source"], r["verdict"]) for r in results)
    L = ["# Evaluation report", "",
         f"Plans: `{Path(a.plans).name}` · {len(results)} scored cases · generated by `code/evaluation/main.py`.", "",
         "## How cases are reviewed", "",
         "Each case is checked from evidence retrieval to the recommendation (details in `evaluation.json`):",
         "",
         "- **Evidence** — the trace shows the brief, scopes, performance and ad limits were retrieved; creative was "
         "inspected when the question is about creative; every cited source exists and was reported on or before "
         "`as_of`; each funded pair cites its own scope and delivery/outcome records.",
         "- **Reasoning** — every decision metric matches a recomputation from the records visible at `as_of` "
         "(value, status, `meets_limit`); analysed A/B tests exist and were reported by the cutoff; proposed tests "
         "carry a decision rule and, when the question names a price, cost/budget fields with consistent arithmetic.",
         "- **Decision** — allocations use eligible scopes and client ads, fund only pairs with a confirmed primary "
         "metric and a secondary metric inside the limit, respect ad-limit and scope caps and the budget, and "
         "`unallocated = budget − allocations`. A plan that funds different pairs than the default rule is WARN "
         "for review, not FAIL, because a measurement definition or limit version can justify it.",
         "",
         "Verdict: **FAIL** if any hard check fails, **WARN** if something needs a reader's look, else **PASS**. "
         + ("A Claude judge (`claude -p --model " + a.judge_model + "`, a different model from the Haiku agent) "
            f"reviewed {len(judged)} cases; its verdict is in the Judge column." if judged else
            "The Claude judge (`--judge N`) was not run for this report."), "",
         "## Summary", "",
         f"- PASS {counts['PASS']} · WARN {counts['WARN']} · FAIL {counts['FAIL']}",
         "- By plan source: " + ", ".join(f"{s} {v} {n}" for (s, v), n in sorted(by_src.items()))]
    if judged:
        jc = Counter(v.get("verdict") for v in judged.values())
        L.append(f"- Claude judge on {len(judged)} cases (cases with a deterministic WARN first): "
                 + ", ".join(f"{k} {n}" for k, n in sorted(jc.items())))
    L.append("")
    if cal:
        L += ["## Calibration on the 37 worked samples", ""] + cal + [""]
    L += ["## Verdicts", "",
          "| case_id | plan | verdict | evidence | reasoning | decision | judge | reason | relevant steps |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        j = judged.get(r["case_id"])
        jtxt = f"{j.get('verdict')}: {j.get('reason', '')}" if j else ""
        cell = lambda s: str(s).replace("|", "\\|").replace("\n", " ")  # noqa: E731
        L.append(f"| {r['case_id']} | {r['source']} | **{r['verdict']}** | {r['evidence']} | {r['reasoning']} | "
                 f"{r['decision']} | {cell(jtxt)} | {cell(reason_text(r))} | {cell(steps_text(r))} |")
    Path(a.out).write_text("\n".join(L) + "\n", encoding="utf-8", newline="\n")
    (HERE / "evaluation.json").write_text(json.dumps({"results": results, "judge": judged}, ensure_ascii=False,
                                                     indent=1, default=str), encoding="utf-8", newline="\n")
    print(f"wrote {a.out}: {dict(counts)}; judged {len(judged)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

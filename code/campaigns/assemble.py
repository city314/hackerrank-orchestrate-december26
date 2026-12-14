"""Turn the model's answer plus code-computed numbers into one output.csv row, verify it,
repair once through the model, and fall back to the deterministic candidate if needed."""
from __future__ import annotations

import json

from .candidates import candidate_plan
from .data import Dataset
from .metrics import case_pairs, r2
from .runner import extract_json, run_claude, run_opencode
from .verify import HEADER, source_record, verify

MESSAGE = ("Write the campaign plan for {case_id} from the attached evidence bundle. "
           "Follow your instructions and reply with the JSON object only.")
class QuotaError(RuntimeError):
    """The model provider refused for quota reasons: stop the run, do not write a fallback."""


REPAIR = ("Your plan for {case_id} failed these hard checks:\n{errors}\n"
          "Here was your answer:\n```json\n{answer}\n```\n"
          "Return the corrected JSON object only. The attached evidence bundle is unchanged.")


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return int(v) if v == int(v) else r2(v)


def decision_metrics(ds: Dataset, case_id: str, funded: set) -> list[dict]:
    rows = []
    for m in case_pairs(ds, case_id):
        if m["_scope"]["eligible"] != 1 or m["_ad_source"] != "campaign":
            continue
        rows.append({"ad_variant_id": m["ad_variant_id"], "scope": m["scope"], "spend_usd": m["spend_usd"],
                     "qualifying_outcomes": m["qualifying_outcomes"], "primary": m["primary"],
                     "secondary": m["secondary"]})
    rows.sort(key=lambda r: ((r["ad_variant_id"], r["scope"]["scope_id"]) not in funded,))
    return rows


def scope_detail(ds: Dataset, sid: str) -> str:
    cap = ds.scopes[sid]["max_spend_usd"]
    return f"Eligible scope with a ${cap:g} spend cap" if cap is not None else "Eligible scope with no scope spend cap"


def required_refs(ds: Dataset, case_id: str, allocations: list[dict]) -> list[dict]:
    """Records every funded placement rests on."""
    pairs = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in case_pairs(ds, case_id)}
    req = ds.request(case_id)
    refs = [{"source_id": case_id, "detail": f"${req['budget_usd']:g} budget, objective {req['objective']}, "
                                              f"{req['secondary_metric']} {req['secondary_operator']} "
                                              f"{req['secondary_limit_pct']:g}%, cutoff {req['as_of']}"}]
    for a in allocations:
        k = (a["ad_variant_id"], a["scope"]["scope_id"])
        m = pairs.get(k)
        sid = k[1]
        refs.append({"source_id": sid, "detail": scope_detail(ds, sid)})
        if not m:
            continue
        for rid in m["_outcome_reports"]:
            refs.append({"source_id": rid, "detail": f"{k[0]} in {sid}: {m['qualifying_outcomes']} qualifying outcomes "
                                                      f"on ${m['spend_usd']:g} spend"})
        for rid in m["_secondary_reports"]:
            s = m["secondary"]
            refs.append({"source_id": rid, "detail": f"{k[0]} in {sid}: {s['name']} {s['value']}% ({s['status']})"})
        if m["_ad_limit"]:
            l = m["_ad_limit"]
            cap = (f"capped at ${l['max_spend_usd']:g}" if l["max_spend_usd"] is not None
                   else f"limited to {l['remaining_capacity']} more fulfilled outcomes")
            refs.append({"source_id": l["limit_id"], "detail": f"{k[0]} in {sid} {cap}"})
    # The reports behind every eligible pair compared in decision_metrics.
    for k, m in pairs.items():
        if m["_scope"]["eligible"] != 1 or m["_ad_source"] != "campaign":
            continue
        refs.append({"source_id": k[1], "detail": scope_detail(ds, k[1])})
        for rid in m["_outcome_reports"]:
            p = m["primary"]
            refs.append({"source_id": rid, "detail": f"{k[0]} in {k[1]}: {m['qualifying_outcomes']} qualifying outcomes "
                                                      f"on ${m['spend_usd']:g} spend ({p['name']} {p['value']}, {p['status']})"})
        for rid in m["_secondary_reports"]:
            s = m["secondary"]
            v = f"{s['value']}%" if s["value"] is not None else "not yet settled"
            refs.append({"source_id": rid, "detail": f"{k[0]} in {k[1]}: {s['name']} {v} ({s['status']})"})
    return refs


def build_row(ds: Dataset, case_id: str, answer: dict | None, notes: list[str]) -> dict:
    req = ds.request(case_id)
    as_of = req["as_of"]
    answer = answer or {}
    allocs = []
    for a in answer.get("allocations") or []:
        sid = a.get("scope_id") or (a.get("scope") or {}).get("scope_id")
        amt = _num(a.get("allocation_usd"))
        if a.get("ad_variant_id") and sid and amt:
            allocs.append({"ad_variant_id": a["ad_variant_id"], "scope": {"scope_id": sid}, "allocation_usd": amt})
    total = sum(a["allocation_usd"] for a in allocs)
    unallocated = _num(req["budget_usd"] - total)

    comps = []
    for c in answer.get("comparisons") or []:
        if not isinstance(c, dict):
            continue
        c = dict(c)
        for f in ("arms", "varied", "held_fixed"):
            v = c.get(f)
            c[f] = [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v else [])
        if c.get("status") == "proposed":
            c["comparison_id"] = None
            if c.get("estimated_cost_usd") is not None:
                est = _num(c["estimated_cost_usd"])
                c["estimated_cost_usd"] = est
                c["available_for_test_usd"] = unallocated
                c["fits_budget"] = est is not None and unallocated is not None and est <= unallocated + 1e-9
        comps.append(c)

    creatives = [c for c in (answer.get("creative_recommendations") or []) if isinstance(c, dict)]

    refs, seen = [], set()
    for e in (answer.get("evidence_refs") or []) + required_refs(ds, case_id, allocs):
        if not isinstance(e, dict):
            continue
        sid = e.get("source_id")
        rec = source_record(ds, sid)
        if sid in seen:
            continue
        if rec is None or (rec["reported_on"] and rec["reported_on"] > as_of):
            notes.append(f"dropped evidence ref {sid}: {'unknown id' if rec is None else 'after cutoff'}")
            continue
        seen.add(sid)
        refs.append({"source_id": sid, "detail": str(e.get("detail") or "")})
    for c in creatives:  # a cited creative source must be in the evidence list
        sid = c.get("source_id")
        rec = source_record(ds, sid) if sid else None
        if sid and sid not in seen and rec and not (rec["reported_on"] and rec["reported_on"] > as_of):
            seen.add(sid)
            refs.append({"source_id": sid, "detail": str(c.get("reference") or c.get("element") or "")})

    funded = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in allocs}
    row = {
        "case_id": case_id,
        "allocations_json": allocs,
        "unallocated_budget_usd": unallocated,
        "decision_metrics_json": decision_metrics(ds, case_id, funded),
        "creative_recommendations_json": creatives,
        "comparisons_json": comps,
        "evidence_refs_json": refs,
        "rationale": " ".join(str(answer.get("rationale") or "").split()),
    }
    return row


def to_csv_row(row: dict) -> dict:
    out = {}
    for k in HEADER:
        v = row[k]
        out[k] = json.dumps(v, ensure_ascii=False, separators=(",", ":")) if k.endswith("_json") else v
    return out


def fallback_answer(ds: Dataset, case_id: str) -> dict:
    p = candidate_plan(ds, case_id)
    req = ds.request(case_id)
    allocs = [{"ad_variant_id": a["ad_variant_id"], "scope_id": a["scope"]["scope_id"],
               "allocation_usd": a["allocation_usd"]} for a in p["allocations"]]
    funded = ", ".join(f"{a['ad_variant_id']} in {a['scope_id']} (${a['allocation_usd']:g})" for a in allocs) or "nothing"
    return {"allocations": allocs, "rationale":
            f"Fund {funded}: these are the eligible client placements with a confirmed {req['objective']} result "
            f"and a {req['secondary_metric']} that meets the {req['secondary_operator']} {req['secondary_limit_pct']:g}% "
            f"limit at the {req['as_of']} cutoff, funded in order of efficiency within scope caps, ad limits and the "
            f"budget. The remaining money stays unallocated until more placements qualify."}


def plan_case(ds: Dataset, case_id: str, bundle: dict, model: str | None = None,
              provider: str = "opencode") -> dict:
    """Return {"row", "attempts", "usage", "notes", "source"}."""
    bundle_text = json.dumps(bundle, ensure_ascii=False, default=str)
    attempts, notes = [], []
    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost": 0.0}

    def call(msg):
        fn = run_claude if provider == "claude" else run_opencode
        r = fn(msg, attachment=bundle_text, model=model)
        for k, v in r["usage"].items():
            usage[k] = usage.get(k, 0) + v
        attempts.append({"message": msg[:4000], "text": r["text"], "error": r["error"], "seconds": r["seconds"],
                         "usage": r["usage"], "tools_called": r["tools_called"], "model": r["model"]})
        return r

    r = call(MESSAGE.format(case_id=case_id))
    answer = extract_json(r["text"]) if not r["error"] else None
    limit_hit = bool(r["error"]) and any(w in json.dumps(r["error"]).lower() for w in ("free", "usage-limit"))
    if limit_hit:
        raise QuotaError(json.dumps(r["error"])[:300])
    if answer is None:
        r = call(MESSAGE.format(case_id=case_id))  # one retry for a broken or empty reply
        answer = extract_json(r["text"]) if not r["error"] else None
    source = "model"
    if answer is None:
        source = "fallback"
        notes.append("model gave no usable JSON; deterministic fallback used")
        answer = fallback_answer(ds, case_id)
    row = build_row(ds, case_id, answer, notes)
    errors, warnings = verify(ds, to_csv_row(row))
    if errors and source == "model":
        r = call(REPAIR.format(case_id=case_id, errors="\n".join(f"- {e}" for e in errors),
                               answer=json.dumps(answer, ensure_ascii=False)[:12000]))
        fixed = extract_json(r["text"]) if not r["error"] else None
        if fixed:
            row2 = build_row(ds, case_id, fixed, notes)
            e2, w2 = verify(ds, to_csv_row(row2))
            if len(e2) < len(errors):
                answer, row, errors, warnings = fixed, row2, e2, w2
                source = "model_repaired"
    if errors:
        # Keep the model's text but replace the allocation with the verified candidate.
        notes.append("verifier errors after repair: " + "; ".join(errors))
        fb = fallback_answer(ds, case_id)
        patched = dict(answer, allocations=fb["allocations"])
        if source == "fallback":
            patched = fb
        row = build_row(ds, case_id, patched, notes)
        errors, warnings = verify(ds, to_csv_row(row))
        if errors:
            row = build_row(ds, case_id, fb, notes)
            errors, warnings = verify(ds, to_csv_row(row))
        source += "+candidate_allocation"
    return {"row": row, "attempts": attempts, "usage": usage, "notes": notes, "source": source,
            "verifier_errors": errors, "verifier_warnings": warnings}

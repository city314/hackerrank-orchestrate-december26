"""Hard checks on one plan row. Used by the pipeline (repair loop) and by the evaluator."""
from __future__ import annotations

import json
import re

INTERNAL = re.compile(r"candidate plan|evidence bundle|in the bundle|the bundle (?:contains|shows|has|lists|gives|does)|"
                      r"pipeline|deterministic rule", re.I)

from .candidates import qualifies
from .data import Dataset
from .metrics import case_pairs

JSON_COLS = ["allocations_json", "decision_metrics_json", "creative_recommendations_json",
             "comparisons_json", "evidence_refs_json"]
HEADER = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
          "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]
STATUSES = {"confirmed", "pending", "unavailable", "partial_window", "projected"}


def source_record(ds: Dataset, sid: str) -> dict | None:
    """Return a dict with at least `reported_on` (may be None) if the source id exists."""
    if not isinstance(sid, str):
        return None
    if sid.startswith("case_"):
        return {"reported_on": None} if (sid in ds.requests or sid in ds.sample_requests) else None
    if sid.startswith("scope_"):
        return {"reported_on": None} if sid in ds.scopes else None
    if sid.startswith("delivery_"):
        d = ds.deliveries.get(sid)
        return {"reported_on": d["delivery_date"]} if d else None
    if sid.startswith("ad-limit_"):
        return next(({"reported_on": l["reported_on"]} for l in ds.ad_limits if l["limit_id"] == sid), None)
    if sid.startswith("ad_"):
        return {"reported_on": None} if sid in ds.ads else None
    if sid.startswith("outcome-report_"):
        return next(({"reported_on": o["reported_on"]} for o in ds.outcomes if o["report_id"] == sid), None)
    if sid.startswith("secondary-report_"):
        return next(({"reported_on": o["reported_on"]} for o in ds.secondaries if o["report_id"] == sid), None)
    if sid.startswith("ab-test_"):
        rows = ds.ab_by_comparison.get(sid)
        return {"reported_on": min(r["reported_on"] for r in rows)} if rows else None
    if sid.startswith("video-segment_"):
        return next(({"reported_on": s["reported_on"]} for s in ds.segments if s["segment_report_id"] == sid), None)
    if sid.startswith("arm_"):
        return {"reported_on": None} if any(a["arm_id"] == sid for a in ds.ab_tests) else None
    return None


def parse_row(row: dict) -> tuple[dict, list[str]]:
    errs = []
    out = {"case_id": row.get("case_id"), "rationale": row.get("rationale") or ""}
    for c in JSON_COLS:
        try:
            v = json.loads(row.get(c) or "")
            if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
                errs.append(f"{c}: must be a JSON array of objects")
                v = []
        except (json.JSONDecodeError, TypeError):
            errs.append(f"{c}: invalid JSON")
            v = []
        out[c] = v
    try:
        out["unallocated_budget_usd"] = float(row.get("unallocated_budget_usd"))
    except (TypeError, ValueError):
        errs.append("unallocated_budget_usd: not a number")
        out["unallocated_budget_usd"] = None
    return out, errs


def verify(ds: Dataset, row: dict) -> tuple[list[str], list[str]]:
    """Return (errors, warnings). Errors break a hard rule; warnings need a human or judge look."""
    plan, errors = parse_row(row)
    warnings: list[str] = []
    case_id = plan["case_id"]
    req = ds.request(case_id)
    as_of = req["as_of"]
    pairs = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in case_pairs(ds, case_id)}
    case_scope_ids = {s["scope_id"] for s in ds.scopes_by_case[case_id]}

    # Allocations
    total = 0.0
    by_scope: dict[str, float] = {}
    for a in plan["allocations_json"]:
        ad = a.get("ad_variant_id")
        sid = (a.get("scope") or {}).get("scope_id")
        amt = a.get("allocation_usd")
        if not isinstance(amt, (int, float)) or amt <= 0:
            errors.append(f"allocation {ad}/{sid}: allocation_usd must be a positive number")
            continue
        total += amt
        by_scope[sid] = by_scope.get(sid, 0) + amt
        if sid not in case_scope_ids:
            errors.append(f"allocation {ad}/{sid}: scope is not one of this case's scopes")
            continue
        scope = ds.scopes[sid]
        if scope["eligible"] != 1:
            errors.append(f"allocation {ad}/{sid}: scope is not eligible")
        adrec = ds.ads.get(ad)
        if not adrec:
            errors.append(f"allocation {ad}/{sid}: unknown ad")
            continue
        if adrec["ad_source"] != "campaign" or adrec["campaign_id"] != req["campaign_id"]:
            errors.append(f"allocation {ad}/{sid}: ad is not a client ad of {req['campaign_id']}")
        m = pairs.get((ad, sid))
        if m is None:
            warnings.append(f"allocation {ad}/{sid}: no delivery evidence for this ad in this scope")
        else:
            ok, why = qualifies(m)
            if not ok:
                errors.append(f"allocation {ad}/{sid}: not fundable ({why})")
            lim = m["_ad_limit"]
            if lim and lim["max_spend_usd"] is not None and amt > lim["max_spend_usd"] + 1e-6:
                errors.append(f"allocation {ad}/{sid}: ${amt} exceeds {lim['limit_id']} cap ${lim['max_spend_usd']}")
    for sid, amt in by_scope.items():
        cap = ds.scopes.get(sid, {}).get("max_spend_usd")
        if cap is not None and amt > cap + 1e-6:
            errors.append(f"scope {sid}: ${amt} allocated exceeds scope cap ${cap}")
    budget = req["budget_usd"]
    if total > budget + 1e-6:
        errors.append(f"allocations total ${total} exceed budget ${budget}")
    if plan["unallocated_budget_usd"] is not None and abs(plan["unallocated_budget_usd"] - (budget - total)) > 0.011:
        errors.append(f"unallocated_budget_usd {plan['unallocated_budget_usd']} != budget {budget} - allocations {total}")

    # Decision metrics must match recomputation
    for d in plan["decision_metrics_json"]:
        k = (d.get("ad_variant_id"), (d.get("scope") or {}).get("scope_id"))
        m = pairs.get(k)
        if m is None:
            warnings.append(f"decision_metrics {k}: pair not in this case's deliveries")
            continue
        for part in ("primary", "secondary"):
            got = d.get(part) or {}
            exp = m[part]
            if got.get("status") not in STATUSES:
                errors.append(f"decision_metrics {k} {part}.status invalid: {got.get('status')}")
            gv, ev = got.get("value"), exp["value"]
            if (gv is None) != (ev is None) or (gv is not None and abs(float(gv) - float(ev)) > 0.011):
                errors.append(f"decision_metrics {k} {part}.value {gv} != recomputed {ev}")
            if got.get("status") != exp["status"]:
                warnings.append(f"decision_metrics {k} {part}.status {got.get('status')} vs recomputed {exp['status']}")
        if (d.get("secondary") or {}).get("meets_limit") != m["secondary"]["meets_limit"]:
            errors.append(f"decision_metrics {k} meets_limit {(d.get('secondary') or {}).get('meets_limit')} "
                          f"!= recomputed {m['secondary']['meets_limit']}")
    funded = {(a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id")) for a in plan["allocations_json"]}
    listed = {(d.get("ad_variant_id"), (d.get("scope") or {}).get("scope_id")) for d in plan["decision_metrics_json"]}
    for k in funded - listed:
        errors.append(f"decision_metrics: funded pair {k} has no metrics entry")

    # Comparisons
    for c in plan["comparisons_json"]:
        st = c.get("status")
        for f in ("arms", "varied", "held_fixed"):
            v = c.get(f)
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                errors.append(f"comparison {c.get('comparison_id')}: {f} must be a list of strings")
        if st == "analyzed":
            if not ds.ab_by_comparison.get(c.get("comparison_id")):
                errors.append(f"comparison: analyzed comparison_id {c.get('comparison_id')} not found")
            if not c.get("finding"):
                errors.append(f"comparison {c.get('comparison_id')}: analyzed test needs a finding")
        elif st == "proposed":
            if c.get("comparison_id") is not None:
                errors.append("comparison: proposed test must have comparison_id null")
            if not c.get("decision_rule"):
                errors.append("comparison: proposed test needs a decision_rule")
        else:
            errors.append(f"comparison: status must be analyzed or proposed, got {st}")

    # Creative recommendations
    for cr in plan["creative_recommendations_json"]:
        ad = cr.get("ad_variant_id")
        if ad is not None and ad not in ds.ads:
            errors.append(f"creative recommendation: unknown ad {ad}")
        if not cr.get("element") or not cr.get("proposed_change"):
            errors.append("creative recommendation: needs element and proposed_change")

    # Evidence
    if not plan["evidence_refs_json"]:
        errors.append("evidence_refs_json is empty")
    for e in plan["evidence_refs_json"]:
        sid = e.get("source_id")
        rec = source_record(ds, sid)
        if rec is None:
            errors.append(f"evidence {sid}: source id not found")
        elif rec["reported_on"] and rec["reported_on"] > as_of:
            errors.append(f"evidence {sid}: reported {rec['reported_on']} after as_of {as_of}")
        if not e.get("detail"):
            warnings.append(f"evidence {sid}: missing detail")
    if not plan["rationale"].strip():
        errors.append("rationale is empty")
    text = json.dumps([plan["rationale"], plan["creative_recommendations_json"], plan["comparisons_json"],
                       plan["evidence_refs_json"]], ensure_ascii=False)
    m = INTERNAL.search(text)
    if m:
        errors.append(f"text mentions internal tooling ('{m.group(0)}'); write as the analyst speaking to the client")
    return errors, warnings

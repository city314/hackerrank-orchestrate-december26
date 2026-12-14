"""Deterministic metric reconstruction for one case at its `as_of` cutoff.

Every number the plan reports is computed here, never by the model.
"""
from __future__ import annotations

from collections import defaultdict

from .data import Dataset

PRIMARY_UNITS = {"cost_per_outcome": "USD", "net_value": "USD", "max_confirmed_outcomes": "count"}


def visible(rec: dict, as_of: str) -> bool:
    return (rec.get("reported_on") or "") <= as_of


def r2(x: float | None) -> float | None:
    return None if x is None else round(x + 0.0, 2)


def latest(reports: list[dict]) -> dict | None:
    return max(reports, key=lambda r: (r["reported_on"], r["report_id"])) if reports else None


def outcome_for_delivery(ds: Dataset, delivery_id: str, req: dict, event: str | None = None) -> dict:
    """Latest visible qualifying-outcome snapshot for one delivery.

    `event` overrides the success event (used when the model picks a measurement definition).
    """
    as_of = req["as_of"]
    want = event or req["success_event"]
    reps = [o for o in ds.outcomes_by_delivery[delivery_id] if o["stage"] == "outcome"]
    matching = [o for o in reps if o["event"] == want]
    pool = matching or reps
    vis = [o for o in pool if visible(o, as_of)]
    hidden = [o for o in pool if not visible(o, as_of)]
    rep = latest(vis)
    out = {"report": rep, "later_reports": sorted(h["report_id"] for h in hidden),
           "event_matched": bool(matching), "events_available": sorted({o["event"] for o in reps})}
    if rep is None:
        out.update(status="unavailable", count=None)
    elif rep["count"] is None:
        out.update(status="pending", count=None, settles_on=rep["settles_on"])
    else:
        out.update(status="confirmed", count=rep["count"])
    return out


def secondary_for_delivery(ds: Dataset, delivery_id: str, req: dict) -> dict:
    as_of = req["as_of"]
    reps = [s for s in ds.secondaries_by_delivery[delivery_id] if s["metric"] == req["secondary_metric"]]
    vis = [s for s in reps if visible(s, as_of)]
    rep = latest(vis)
    out = {"report": rep, "later_reports": sorted(s["report_id"] for s in reps if not visible(s, as_of))}
    if rep is None:
        out.update(status="unavailable", numerator=None, denominator=None)
    elif rep["numerator"] is None:
        out.update(status="pending", numerator=None, denominator=rep["denominator"], settles_on=rep["settles_on"])
    elif not rep["denominator"]:
        out.update(status="unavailable", numerator=rep["numerator"], denominator=rep["denominator"])
    else:
        out.update(status="confirmed", numerator=rep["numerator"], denominator=rep["denominator"])
    return out


def meets(value: float | None, op: str, limit: float) -> bool | None:
    if value is None:
        return None
    return {"<=": value <= limit, "<": value < limit, ">=": value >= limit, ">": value > limit}[op]


def effective_limit(ds: Dataset, scope_id: str, ad_id: str, as_of: str) -> dict | None:
    """Default rule: newest limit already in force and published by the cutoff."""
    lims = [l for l in ds.limits_by_scope_ad[(scope_id, ad_id)]
            if l["reported_on"] <= as_of and l["effective_on"] <= as_of]
    return max(lims, key=lambda l: (l["effective_on"], l["reported_on"], l["limit_id"])) if lims else None


def pair_metrics(ds: Dataset, req: dict, scope_id: str, ad_id: str, deliveries: list[dict],
                 event: str | None = None) -> dict:
    """Primary and secondary metrics for one ad x scope, pooling its visible deliveries."""
    as_of = req["as_of"]
    dels = [d for d in deliveries if d["delivery_date"] <= as_of]
    spend = sum(d["spend_usd"] for d in dels)
    outs = [outcome_for_delivery(ds, d["delivery_id"], req, event) for d in dels]
    secs = [secondary_for_delivery(ds, d["delivery_id"], req) for d in dels]

    obj = req["objective"]
    if outs and all(o["status"] == "confirmed" for o in outs):
        n = sum(o["count"] for o in outs)
        p_status = "confirmed"
    else:
        n = None
        p_status = "pending" if any(o["status"] == "pending" for o in outs) else "unavailable"
    value = None
    if n is not None:
        if obj == "cost_per_outcome":
            value = r2(spend / n) if n else None
            if not n:
                p_status = "unavailable"
        elif obj == "net_value":
            unit = req.get("outcome_value_usd") or 0
            inc = req.get("incentive_cost_usd") or 0
            value = r2(n * unit - spend - n * inc)
        elif obj == "max_confirmed_outcomes":
            value = n
    primary = {"name": obj, "value": value, "unit": PRIMARY_UNITS.get(obj, "USD"), "status": p_status}

    op, limit = req["secondary_operator"], req["secondary_limit_pct"]
    if secs and all(s["status"] == "confirmed" for s in secs):
        num = sum(s["numerator"] for s in secs)
        den = sum(s["denominator"] for s in secs)
        s_value, s_status = r2(100.0 * num / den), "confirmed"
    else:
        num = den = None
        s_value = None
        s_status = "pending" if any(s["status"] == "pending" for s in secs) else "unavailable"
    secondary = {"name": req["secondary_metric"], "value": s_value, "unit": "percent", "status": s_status,
                 "operator": op, "limit": limit, "meets_limit": meets(s_value, op, limit)}
    if num is not None:
        secondary.update(numerator=num, denominator=den)

    lim = effective_limit(ds, scope_id, ad_id, as_of)
    return {
        "ad_variant_id": ad_id,
        "scope": {"scope_id": scope_id},
        "spend_usd": r2(spend),
        "qualifying_outcomes": n,
        "primary": primary,
        "secondary": secondary,
        "_deliveries": [d["delivery_id"] for d in dels],
        "_outcome_reports": [o["report"]["report_id"] for o in outs if o["report"]],
        "_secondary_reports": [s["report"]["report_id"] for s in secs if s["report"]],
        "_later_reports": sorted({r for x in outs + secs for r in x["later_reports"]}),
        "_event_matched": all(o["event_matched"] for o in outs) if outs else None,
        "_ad_limit": lim,
    }


def case_pairs(ds: Dataset, case_id: str) -> list[dict]:
    """Metrics for every client ad x scope pair in the case's scopes."""
    req = ds.request(case_id)
    out = []
    for scope in ds.scopes_by_case[case_id]:
        by_ad = defaultdict(list)
        for d in ds.deliveries_by_scope[scope["scope_id"]]:
            by_ad[d["ad_id"]].append(d)
        for ad_id, dels in sorted(by_ad.items()):
            m = pair_metrics(ds, req, scope["scope_id"], ad_id, dels)
            m["_scope"] = scope
            m["_ad_source"] = ds.ads.get(ad_id, {}).get("ad_source")
            out.append(m)
    return out

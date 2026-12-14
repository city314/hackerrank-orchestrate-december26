"""Deterministic candidate plan: which eligible ad x scope pairs can be funded, and how much.

The model may override choices that need reading (measurement definitions, limit versions),
but this is the default and the fallback row when the model fails.
"""
from __future__ import annotations

from .data import Dataset
from .metrics import case_pairs, r2

BETTER_LOW = {"cost_per_outcome"}


def rank_value(m: dict, objective: str) -> float:
    """Lower is better. Efficiency per dollar of observed spend."""
    v = m["primary"]["value"]
    if objective in BETTER_LOW:
        return v
    spend = m["spend_usd"] or 0
    if objective == "net_value":
        return -(v / spend) if spend else -v
    # max_confirmed_outcomes: outcomes bought per dollar
    return -(v / spend) if spend else -v


def qualifies(m: dict) -> tuple[bool, str]:
    s = m["_scope"]
    if s["eligible"] != 1:
        return False, "scope not eligible"
    if m["_ad_source"] != "campaign":
        return False, "peer ad"
    if m["primary"]["status"] != "confirmed" or m["primary"]["value"] is None:
        return False, f"primary {m['primary']['status']}"
    if m["secondary"]["meets_limit"] is not True:
        return False, f"secondary {m['secondary']['status']} meets_limit={m['secondary']['meets_limit']}"
    lim = m["_ad_limit"]
    if lim is not None and lim["max_spend_usd"] is not None and lim["max_spend_usd"] <= 0:
        return False, f"{lim['limit_id']} caps spend at 0"
    return True, "ok"


def pair_cap(m: dict) -> float:
    cap = m["_scope"]["max_spend_usd"]
    lim = m["_ad_limit"]
    if lim is not None and lim["max_spend_usd"] is not None:
        cap = min(cap, lim["max_spend_usd"]) if cap is not None else lim["max_spend_usd"]
    return cap if cap is not None else float("inf")  # no scope cap and no ad limit: bounded by the budget


def candidate_plan(ds: Dataset, case_id: str, pairs: list[dict] | None = None) -> dict:
    req = ds.request(case_id)
    pairs = pairs if pairs is not None else case_pairs(ds, case_id)
    obj = req["objective"]
    budget = req["budget_usd"]

    funded = []
    reasons = {}
    for m in pairs:
        ok, why = qualifies(m)
        reasons[(m["ad_variant_id"], m["scope"]["scope_id"])] = why
        if ok:
            funded.append(m)

    # Greedy over all qualifying pairs, most efficient first. Each pair takes what is left of
    # its ad cap, its scope cap and the budget.
    order = sorted(funded, key=lambda m: (rank_value(m, obj), m["ad_variant_id"], m["scope"]["scope_id"]))
    remaining = budget
    # An eligible scope with a NULL cap has no scope-level cap (assumption; the samples always carry a cap).
    scope_left = {m["scope"]["scope_id"]: (m["_scope"]["max_spend_usd"] if m["_scope"]["max_spend_usd"] is not None
                                           else float("inf")) for m in funded}
    allocations = []
    for m in order:
        sid = m["scope"]["scope_id"]
        amt = min(pair_cap(m), scope_left[sid], remaining)
        amt = float(int(amt)) if amt == int(amt) else r2(amt)
        if amt <= 0:
            continue
        allocations.append({"ad_variant_id": m["ad_variant_id"], "scope": {"scope_id": sid},
                            "allocation_usd": amt})
        remaining -= amt
        scope_left[sid] -= amt
    total = sum(a["allocation_usd"] for a in allocations)
    return {"allocations": allocations, "unallocated_budget_usd": r2(budget - total), "reasons": reasons}

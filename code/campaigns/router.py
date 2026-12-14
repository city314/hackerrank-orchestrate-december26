"""Route each request to a priority group for the model run.

Group 1: the question asks for more than an allocation AND the data has a trap the default rule may miss.
Group 2: data trap only. Group 3: extra ask only. Group 4: plain allocation on clean data.
Cases the model does not reach keep the verified deterministic plan.
"""
from __future__ import annotations

import re

from .candidates import candidate_plan
from .data import Dataset
from .metrics import case_pairs

ASK = re.compile(r"test|a/b|compar|creative|video|image|photo|copy|headline|caption|timestamp|opening|scene|brief|"
                 r"peer|competitor|language|forecast|project|range|bound|uncertain|price|fee|cost of|deadline|"
                 r"settle|edit|cut|shot|frame|CTA|call to action", re.I)


def flags(ds: Dataset, case_id: str) -> dict:
    req = ds.request(case_id)
    as_of = req["as_of"]
    pairs = case_pairs(ds, case_id)
    el = [m for m in pairs if m["_scope"]["eligible"] == 1]
    f = {
        "extra_ask": bool(ASK.search(req["question"])),
        "measurement_definition": any(o["measurement_definition"] for m in el for d in m["_deliveries"]
                                      for o in ds.outcomes_by_delivery[d]
                                      if o["stage"] == "outcome" and o["reported_on"] <= as_of),
        "several_limit_versions": any(len([l for l in ds.limits_by_scope_ad[(m["scope"]["scope_id"], m["ad_variant_id"])]
                                           if l["reported_on"] <= as_of]) > 1 for m in el),
        "capacity_limit": any(bool(m["_ad_limit"]) and m["_ad_limit"]["remaining_capacity"] is not None for m in el),
        "no_candidate_allocation": not candidate_plan(ds, case_id, pairs)["allocations"],
        "non_cost_objective": req["objective"] != "cost_per_outcome",
        "incentive_cost": bool(req["incentive_cost_usd"]),
        "uncapped_eligible_scope": any(s["eligible"] == 1 and s["max_spend_usd"] is None
                                       for s in ds.scopes_by_case[case_id]),
    }
    f["data_trap"] = any(v for k, v in f.items() if k != "extra_ask")
    return f


def group(ds: Dataset, case_id: str) -> int:
    f = flags(ds, case_id)
    return {(True, True): 1, (False, True): 2, (True, False): 3, (False, False): 4}[(f["extra_ask"], f["data_trap"])]

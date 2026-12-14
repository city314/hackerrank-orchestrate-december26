"""Agent tools. Each tool is a plain function; `Toolbox` records every call for the trace.

The pipeline calls the tools for a case and hands the results to the model as one evidence
bundle, so the model reads instead of browsing. Numbers come from metrics.py.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from .candidates import candidate_plan, pair_cap, qualifies
from .data import CACHE_ROOT, REPO_ROOT, Dataset
from .metrics import case_pairs, pair_metrics, visible

MEDIA_CACHE = CACHE_ROOT / "media"


def _public(m: dict) -> dict:
    return {k: v for k, v in m.items() if not k.startswith("_")}


class Toolbox:
    def __init__(self, ds: Dataset, case_id: str):
        self.ds = ds
        self.case_id = case_id
        self.req = ds.request(case_id)
        self.trace: list[dict] = []

    def _log(self, tool: str, args: dict, result):
        self.trace.append({"type": "tool_call", "tool": tool, "args": args,
                           "result_chars": len(json.dumps(result, ensure_ascii=False, default=str))})
        return result

    # --- tools ---------------------------------------------------------------------------
    def get_request(self):
        r = {k: v for k, v in self.req.items()}
        return self._log("get_request", {"case_id": self.case_id}, r)

    def get_brief(self):
        return self._log("get_brief", {"campaign_id": self.req["campaign_id"]}, self.ds.brief(self.req["campaign_id"]))

    def list_scopes(self):
        keep = ["scope_id", "country", "region", "audience", "platform", "channel", "device", "os", "language",
                "age_band", "eligible", "max_spend_usd"]
        res = [{k: s[k] for k in keep} for s in self.ds.scopes_by_case[self.case_id]]
        return self._log("list_scopes", {"case_id": self.case_id}, res)

    def query_performance(self):
        """Metrics for every client ad x scope pair, with the source ids behind them."""
        as_of = self.req["as_of"]
        out = []
        for m in case_pairs(self.ds, self.case_id):
            row = _public(m)
            ok, why = qualifies(m)
            row["fundable"] = ok
            row["fundable_reason"] = why
            row["deliveries"] = []
            for did in m["_deliveries"]:
                d = self.ds.deliveries[did]
                row["deliveries"].append({k: d[k] for k in ("delivery_id", "delivery_date", "impressions", "clicks",
                                                             "interactions", "video_starts", "spend_usd")})
            row["outcome_reports"] = []
            for did in m["_deliveries"]:
                for o in self.ds.outcomes_by_delivery[did]:
                    if visible(o, as_of):
                        row["outcome_reports"].append({k: o[k] for k in ("report_id", "event", "stage", "count",
                                                                         "reported_on", "settles_on",
                                                                         "measurement_definition") if o[k] is not None})
            row["secondary_reports"] = []
            for did in m["_deliveries"]:
                for s in self.ds.secondaries_by_delivery[did]:
                    if visible(s, as_of):
                        row["secondary_reports"].append({k: s[k] for k in ("report_id", "metric", "numerator",
                                                                           "denominator", "window_days", "reported_on",
                                                                           "settles_on") if s[k] is not None})
            row["reports_published_after_cutoff"] = m["_later_reports"]
            if m["_scope"]["eligible"] != 1:  # keep ineligible pairs short
                row = {k: row[k] for k in ("ad_variant_id", "scope", "spend_usd", "qualifying_outcomes", "primary",
                                           "secondary", "fundable", "fundable_reason", "deliveries")}
            out.append(row)
        return self._log("query_performance", {"case_id": self.case_id}, out)

    def get_ad_limits(self):
        as_of = self.req["as_of"]
        res = []
        for s in self.ds.scopes_by_case[self.case_id]:
            for (sid, ad), lims in self.ds.limits_by_scope_ad.items():
                if sid != s["scope_id"]:
                    continue
                for l in sorted(lims, key=lambda l: (l["effective_on"], l["limit_id"])):
                    if l["reported_on"] <= as_of:
                        res.append(dict(l, in_force_at_cutoff=l["effective_on"] <= as_of))
        return self._log("get_ad_limits", {"case_id": self.case_id}, res)

    def get_ads(self):
        ads = self.ds.ads_by_campaign[self.req["campaign_id"]]
        res = []
        for a in sorted(ads, key=lambda a: a["ad_id"]):
            row = {k: a[k] for k in ("ad_id", "ad_source", "brand", "ad_copy", "cta", "media_path")}
            res.append(row)
        return self._log("get_ads", {"campaign_id": self.req["campaign_id"]}, res)

    def inspect_creative(self, ad_id: str):
        p = MEDIA_CACHE / f"{ad_id}.json"
        res = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
        if res and isinstance(res.get("description"), dict):
            # Keep only segment report ids published by the cutoff; the video itself is fine to describe.
            as_of = self.req["as_of"]
            ok = {s["segment_report_id"] for s in self.ds.segments if s["reported_on"] <= as_of}
            for seg in res["description"].get("segments") or []:
                if isinstance(seg, dict) and isinstance(seg.get("segment_ids"), list):
                    seg["segment_ids"] = [i for i in seg["segment_ids"] if i in ok]
        return self._log("inspect_creative", {"ad_id": ad_id}, res)

    def get_ab_tests(self):
        """Completed comparisons whose arms ran in this case's own scopes."""
        as_of = self.req["as_of"]
        case_dels = {d["delivery_id"] for s in self.ds.scopes_by_case[self.case_id]
                     for d in self.ds.deliveries_by_scope[s["scope_id"]]}
        comps = {cid for cid, rows in self.ds.ab_by_comparison.items()
                 if any(r["delivery_id"] in case_dels for r in rows)}
        res = []
        for cid in sorted(comps):
            rows = self.ds.ab_by_comparison[cid]
            visible_rows = [r for r in rows if r["reported_on"] <= as_of]
            if not visible_rows:
                continue  # not published by the cutoff
            arms = defaultdict(list)
            for r in rows:
                arms[r["arm_id"]].append(r)
            arm_out = []
            for arm_id, ar in sorted(arms.items()):
                dels = [self.ds.deliveries[r["delivery_id"]] for r in ar]
                m = pair_metrics(self.ds, self.req, dels[0]["scope_id"], dels[0]["ad_id"], dels)
                arm_out.append({
                    "arm_id": arm_id, "delivery_ids": [r["delivery_id"] for r in ar],
                    "ad_ids": sorted({d["ad_id"] for d in dels}), "scope_ids": sorted({d["scope_id"] for d in dels}),
                    "assignment_method": ar[0]["assignment_method"], "changed_element": ar[0]["changed_element"],
                    "held_fixed": ar[0]["held_fixed"], "spend_usd": m["spend_usd"],
                    "qualifying_outcomes": m["qualifying_outcomes"], "primary": m["primary"],
                    "secondary": m["secondary"], "outcome_reports": m["_outcome_reports"],
                    "secondary_reports": m["_secondary_reports"],
                })
            res.append({"comparison_id": cid, "reported_on": min(r["reported_on"] for r in rows),
                        "completed_by_cutoff": bool(visible_rows) and len(visible_rows) == len(rows), "arms": arm_out})
        return self._log("get_ab_tests", {"case_id": self.case_id}, res)

    def get_video_segments(self):
        as_of = self.req["as_of"]
        res = []
        for s in self.ds.scopes_by_case[self.case_id]:
            for d in self.ds.deliveries_by_scope[s["scope_id"]]:
                for seg in sorted(self.ds.segments_by_delivery[d["delivery_id"]], key=lambda x: x["segment_start_ms"]):
                    if seg["reported_on"] <= as_of:
                        res.append(dict(seg, ad_id=d["ad_id"], scope_id=s["scope_id"]))
        return self._log("get_video_segments", {"case_id": self.case_id}, res)

    def get_peer_benchmarks(self):
        """Peer ads linked to this campaign, with their delivery context and metrics."""
        res = []
        for a in self.ds.ads_by_campaign[self.req["campaign_id"]]:
            if a["ad_source"] != "peer":
                continue
            by_scope = defaultdict(list)
            for d in self.ds.deliveries.values():
                if d["ad_id"] == a["ad_id"]:
                    by_scope[d["scope_id"]].append(d)
            for sid, dels in by_scope.items():
                sc = self.ds.scopes[sid]
                m = pair_metrics(self.ds, self.req, sid, a["ad_id"], dels)
                defs = sorted({o["measurement_definition"] for d in dels for o in self.ds.outcomes_by_delivery[d["delivery_id"]]
                               if o["measurement_definition"] and o["stage"] == "outcome"})
                res.append({"ad_id": a["ad_id"], "brand": a["brand"], "scope_id": sid,
                            "scope": {k: sc[k] for k in ("country", "region", "audience", "platform", "channel", "language")},
                            "delivery_ids": m["_deliveries"], "spend_usd": m["spend_usd"],
                            "qualifying_outcomes": m["qualifying_outcomes"], "primary": m["primary"],
                            "secondary": m["secondary"], "outcome_reports": m["_outcome_reports"],
                            "secondary_reports": m["_secondary_reports"], "measurement_definitions": defs})
        return self._log("get_peer_benchmarks", {"campaign_id": self.req["campaign_id"]}, res)

    def get_candidate_plan(self):
        p = candidate_plan(self.ds, self.case_id)
        res = {"allocations": p["allocations"], "unallocated_budget_usd": p["unallocated_budget_usd"],
               "rule": "Fund every fundable pair (eligible scope, client ad, confirmed primary, secondary meets the limit) "
                       "in order of efficiency; each takes the least of its ad limit, what is left of its scope cap, "
                       "and the remaining budget."}
        return self._log("get_candidate_plan", {"case_id": self.case_id}, res)


def build_bundle(ds: Dataset, case_id: str) -> tuple[dict, list[dict]]:
    tb = Toolbox(ds, case_id)
    req = tb.get_request()
    bundle = {
        "request": req,
        "brief": tb.get_brief(),
        "scopes": tb.list_scopes(),
        "performance": tb.query_performance(),
        "ad_limits": tb.get_ad_limits(),
        "ads": tb.get_ads(),
        "ab_tests": tb.get_ab_tests(),
        "video_segments": tb.get_video_segments(),
        "peer_benchmarks": tb.get_peer_benchmarks(),
        "candidate_plan": tb.get_candidate_plan(),
    }
    # Creative descriptions for the campaign's ads that have media.
    creatives = {}
    for a in bundle["ads"]:
        if a["media_path"]:
            d = tb.inspect_creative(a["ad_id"])
            if d:
                creatives[a["ad_id"]] = d
    bundle["creatives"] = creatives
    return bundle, tb.trace

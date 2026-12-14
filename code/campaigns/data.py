"""Load the challenge dataset into memory and index it for per-case lookups."""
from __future__ import annotations

import csv
import os
import sqlite3
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET = REPO_ROOT / "dataset"
CODE_DIR = Path(__file__).resolve().parents[1]
# Caches (media descriptions, model plans, usage logs). A packaged code.zip ships its snapshot in
# code/cache/; a development checkout uses <repo>/.cache/. CAMPAIGN_CACHE overrides both.
CACHE_ROOT = Path(os.environ["CAMPAIGN_CACHE"]) if os.environ.get("CAMPAIGN_CACHE") else (
    CODE_DIR / "cache" if (CODE_DIR / "cache").is_dir() else REPO_ROOT / ".cache")

FLOAT_FIELDS = {"budget_usd", "outcome_value_usd", "incentive_cost_usd", "secondary_limit_pct"}


def _rows(db: str, table: str) -> list[dict]:
    con = sqlite3.connect(DATASET / db)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(f"SELECT * FROM {table}")]
    finally:
        con.close()


def _requests(name: str) -> list[dict]:
    with open(DATASET / name, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in FLOAT_FIELDS:
            v = (r.get(k) or "").strip()
            r[k] = float(v) if v else None
    return rows


class Dataset:
    def __init__(self) -> None:
        self.requests = {r["case_id"]: r for r in _requests("marketing_requests.csv")}
        self.sample_requests = {r["case_id"]: r for r in _requests("sample_marketing_requests.csv")}
        self.scopes = {r["scope_id"]: r for r in _rows("case_scopes.sqlite", "case_scopes")}
        self.ads = {r["ad_id"]: r for r in _rows("ads.sqlite", "ads")}
        self.deliveries = {r["delivery_id"]: r for r in _rows("delivery_report.sqlite", "delivery_report")}
        self.outcomes = _rows("outcome_reports.sqlite", "outcome_reports")
        self.secondaries = _rows("secondary_reports.sqlite", "secondary_reports")
        self.ad_limits = _rows("ad_limits.sqlite", "ad_limits")
        self.ab_tests = _rows("ab_tests.sqlite", "ab_tests")
        self.segments = _rows("video_segment_metrics.sqlite", "video_segment_metrics")

        self.scopes_by_case = defaultdict(list)
        for s in self.scopes.values():
            if s["case_id"]:
                self.scopes_by_case[s["case_id"]].append(s)
        self.deliveries_by_scope = defaultdict(list)
        for d in self.deliveries.values():
            self.deliveries_by_scope[d["scope_id"]].append(d)
        self.outcomes_by_delivery = defaultdict(list)
        for o in self.outcomes:
            self.outcomes_by_delivery[o["delivery_id"]].append(o)
        self.secondaries_by_delivery = defaultdict(list)
        for o in self.secondaries:
            self.secondaries_by_delivery[o["delivery_id"]].append(o)
        self.limits_by_scope_ad = defaultdict(list)
        for l in self.ad_limits:
            self.limits_by_scope_ad[(l["scope_id"], l["ad_id"])].append(l)
        self.ab_by_comparison = defaultdict(list)
        self.ab_by_delivery = defaultdict(list)
        for a in self.ab_tests:
            self.ab_by_comparison[a["comparison_id"]].append(a)
            self.ab_by_delivery[a["delivery_id"]].append(a)
        self.segments_by_delivery = defaultdict(list)
        for s in self.segments:
            self.segments_by_delivery[s["delivery_id"]].append(s)
        self.ads_by_campaign = defaultdict(list)
        for a in self.ads.values():
            self.ads_by_campaign[a["campaign_id"]].append(a)

    def request(self, case_id: str) -> dict:
        return self.requests.get(case_id) or self.sample_requests[case_id]

    def brief(self, campaign_id: str) -> str:
        """Return the brief whose front matter or body names this campaign."""
        for p in sorted((DATASET / "campaign_briefs").glob("*.md")):
            text = p.read_text(encoding="utf-8")
            if f"`{campaign_id}`" in text:
                return text
        return ""


@lru_cache(maxsize=1)
def load() -> Dataset:
    return Dataset()

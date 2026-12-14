"""Compare deterministic metrics (and later, plans) with the 37 worked samples. No API calls."""
from __future__ import annotations

import argparse
import csv
import json
import sys

from campaigns.data import DATASET, load
from campaigns.candidates import candidate_plan
from campaigns.metrics import case_pairs


def key(m):
    return (m["ad_variant_id"], m["scope"]["scope_id"])


def close(a, b):
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= 0.011


def compare_metrics(ds, row, verbose):
    mine = {key(m): m for m in case_pairs(ds, row["case_id"])}
    ref = json.loads(row["decision_metrics_json"])
    fields = 0
    ok = 0
    missing = []
    diffs = []
    for r in ref:
        m = mine.get(key(r))
        if not m:
            missing.append(key(r))
            continue
        checks = [
            ("primary.value", m["primary"]["value"], r["primary"].get("value")),
            ("primary.status", m["primary"]["status"], r["primary"].get("status")),
            ("secondary.value", m["secondary"]["value"], r["secondary"].get("value")),
            ("secondary.status", m["secondary"]["status"], r["secondary"].get("status")),
            ("secondary.meets_limit", m["secondary"]["meets_limit"], r["secondary"].get("meets_limit")),
        ]
        if "spend_usd" in r:
            checks.append(("spend_usd", m["spend_usd"], r["spend_usd"]))
        if "qualifying_outcomes" in r:
            checks.append(("qualifying_outcomes", m["qualifying_outcomes"], r["qualifying_outcomes"]))
        for name, a, b in checks:
            fields += 1
            same = close(a, b) if isinstance(a, (int, float)) or isinstance(b, (int, float)) else a == b
            if same:
                ok += 1
            else:
                diffs.append((key(r), name, a, b))
    extra = [k for k in mine if k not in {key(r) for r in ref}]
    if verbose and (diffs or missing):
        print(f"--- {row['case_id']}  ok {ok}/{fields}  missing {missing}  extra {len(extra)}")
        for d in diffs:
            print("   ", d)
    return fields, ok, len(missing), len(extra)


def score_plans(ds, ref_rows, path, verbose):
    """Score a generated CSV (agent run) against the worked samples."""
    from campaigns.verify import verify
    with open(path, encoding="utf-8", newline="") as f:
        gen = {r["case_id"]: r for r in csv.DictReader(f)}
    n = alloc = unal = errs = 0
    recall = []
    comp_ok = 0
    comp_n = 0
    for ref in ref_rows:
        g = gen.get(ref["case_id"])
        if not g:
            continue
        n += 1
        A = lambda r: sorted((x["ad_variant_id"], x["scope"]["scope_id"], float(x["allocation_usd"]))
                             for x in json.loads(r["allocations_json"]))
        same = A(g) == A(ref)
        alloc += same
        unal += close(float(g["unallocated_budget_usd"]), float(ref["unallocated_budget_usd"]))
        e, w = verify(ds, g)
        errs += bool(e)
        rs = {x["source_id"] for x in json.loads(ref["evidence_refs_json"])}
        gs = {x["source_id"] for x in json.loads(g["evidence_refs_json"])}
        recall.append(len(rs & gs) / max(len(rs), 1))
        rc = sorted(c["status"] for c in json.loads(ref["comparisons_json"]))
        gc = sorted(c.get("status") for c in json.loads(g["comparisons_json"]))
        ra = {c.get("comparison_id") for c in json.loads(ref["comparisons_json"]) if c["status"] == "analyzed"}
        ga = {c.get("comparison_id") for c in json.loads(g["comparisons_json"]) if c.get("status") == "analyzed"}
        comp_n += 1
        comp_ok += (rc == gc and ra == ga)
        if verbose and (not same or e or rc != gc or ra != ga):
            print(f"--- {ref['case_id']} alloc_same={same} verifier_errors={e}")
            if not same:
                print("    mine", A(g), "\n    ref ", A(ref))
            if rc != gc or ra != ga:
                print(f"    comparisons mine {gc} {sorted(map(str, ga))} ref {rc} {sorted(map(str, ra))}")
    print(f"\nPLANS {n} cases: allocations {alloc}/{n}, unallocated {unal}/{n}, verifier-error cases {errs}, "
          f"comparison status+ids {comp_ok}/{comp_n}, evidence recall {100*sum(recall)/max(len(recall),1):.0f}%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--case")
    ap.add_argument("--plans", help="generated CSV to score, e.g. .cache/sample_run.csv")
    ap.add_argument("-q", action="store_true")
    a = ap.parse_args()
    ds = load()
    if a.plans:
        with open(DATASET / "sample_output.csv", encoding="utf-8", newline="") as f:
            score_plans(ds, list(csv.DictReader(f)), a.plans, not a.q)
        return 0
    with open(DATASET / "sample_output.csv", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    if a.case:
        rows = [r for r in rows if r["case_id"] == a.case]
    tf = tok = tmiss = textra = 0
    alloc_ok = unalloc_ok = 0
    for row in rows:
        f_, o, mi, ex = compare_metrics(ds, row, not a.q)
        tf += f_; tok += o; tmiss += mi; textra += ex
        plan = candidate_plan(ds, row["case_id"])
        mine = sorted((x["ad_variant_id"], x["scope"]["scope_id"], float(x["allocation_usd"])) for x in plan["allocations"])
        ref = sorted((x["ad_variant_id"], x["scope"]["scope_id"], float(x["allocation_usd"]))
                     for x in json.loads(row["allocations_json"]))
        same = mine == ref
        u_same = close(plan["unallocated_budget_usd"], float(row["unallocated_budget_usd"]))
        alloc_ok += same
        unalloc_ok += u_same
        if not same and not a.q:
            req = ds.request(row["case_id"])
            print(f"=== ALLOC {row['case_id']} {req['objective']} budget {req['budget_usd']}\n    mine {mine}\n    ref  {ref}")
    print(f"\nMETRIC FIELDS {tok}/{tf} = {100*tok/max(tf,1):.1f}%  missing pairs {tmiss}  extra pairs {textra}")
    print(f"ALLOCATIONS exact {alloc_ok}/{len(rows)}   UNALLOCATED {unalloc_ok}/{len(rows)}")


if __name__ == "__main__":
    sys.exit(main())

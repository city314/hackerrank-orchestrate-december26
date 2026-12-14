"""Campaign planning agent: one plan per request, written to output.csv at the repository root.

    python code/main.py                      # all 500 scored requests -> output.csv
    python code/main.py --samples            # the 37 samples -> .cache/sample_run.csv, then scored
    python code/main.py --case case_36       # one case
    python code/main.py --no-llm             # deterministic candidate plans only (dry run)

Plans are cached per case in .cache/plans/<set>/; rerunning skips finished cases unless --force.
Agent traces go to code/traces/<case_id>.json.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import threading  # noqa: E402

from campaigns.assemble import QuotaError, fallback_answer, build_row, plan_case, to_csv_row  # noqa: E402
from campaigns.router import group  # noqa: E402
from campaigns.data import CACHE_ROOT, REPO_ROOT, load  # noqa: E402
from campaigns.tools import build_bundle  # noqa: E402
from campaigns.verify import HEADER, verify  # noqa: E402

CACHE = CACHE_ROOT / "plans"
TRACES = Path(__file__).resolve().parent / "traces"


STOP = threading.Event()


def deterministic_result(ds, case_id: str) -> dict:
    bundle, tool_trace = build_bundle(ds, case_id)
    notes = ["routed to the deterministic plan (no model call)"]
    row = build_row(ds, case_id, fallback_answer(ds, case_id), notes)
    e, w = verify(ds, to_csv_row(row))
    return {"case_id": case_id, "row": row, "attempts": [], "usage": {"calls": 0}, "notes": notes,
            "source": "deterministic", "verifier_errors": e, "verifier_warnings": w, "tool_calls": tool_trace,
            "seconds": 0}


def run_case(ds, case_id: str, set_name: str, force: bool, no_llm: bool, model: str | None,
             provider: str = "opencode") -> dict:
    path = CACHE / set_name / f"{case_id}.json"
    if path.exists() and not force:
        return json.loads(path.read_text(encoding="utf-8"))
    if STOP.is_set():
        raise QuotaError("run stopped after a quota refusal")
    t0 = time.time()
    bundle, tool_trace = build_bundle(ds, case_id)
    if no_llm:
        notes = []
        row = build_row(ds, case_id, fallback_answer(ds, case_id), notes)
        e, w = verify(ds, to_csv_row(row))
        res = {"row": row, "attempts": [], "usage": {"calls": 0}, "notes": notes, "source": "no_llm",
               "verifier_errors": e, "verifier_warnings": w}
    else:
        try:
            res = plan_case(ds, case_id, bundle, model=model, provider=provider)
        except QuotaError:
            STOP.set()
            raise
    res["case_id"] = case_id
    res["tool_calls"] = tool_trace
    res["seconds"] = round(time.time() - t0, 1)
    if not no_llm:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return res


def write_csv(path: Path, results: list[dict]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER, lineterminator="\n")
        w.writeheader()
        for r in results:
            w.writerow(to_csv_row(r["row"]))


def write_trace(res: dict) -> None:
    TRACES.mkdir(exist_ok=True)
    trace = {"case_id": res["case_id"], "source": res["source"], "tool_calls": res["tool_calls"],
             "model_attempts": res["attempts"], "notes": res["notes"],
             "verifier_errors": res["verifier_errors"], "verifier_warnings": res["verifier_warnings"],
             "usage": res["usage"], "seconds": res.get("seconds")}
    (TRACES / f"{res['case_id']}.json").write_text(json.dumps(trace, ensure_ascii=False, indent=1, default=str),
                                                     encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", action="store_true")
    ap.add_argument("--case", action="append")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--model", help="model id for the provider (OpenCode: opencode/deepseek-v4.1-flash-free; "
                                    "Claude: haiku)")
    ap.add_argument("--provider", choices=["opencode", "claude"], default="opencode")
    ap.add_argument("--group", type=int, action="append",
                    help="only call the model for these router groups (1-4); other cases keep cached or "
                         "deterministic plans")
    ap.add_argument("--offline", action="store_true",
                    help="make no model calls: rebuild the CSV from cached model plans, deterministic plans "
                         "for the rest")
    ap.add_argument("--out")
    a = ap.parse_args()

    ds = load()
    set_name = "samples" if a.samples else "scored"
    ids = list(ds.sample_requests if a.samples else ds.requests)
    if a.case:
        ids = [c for c in a.case]
        set_name = "samples" if all(c in ds.sample_requests for c in ids) else "scored"
    all_ids = list(ids)
    if a.group:
        ids = [c for c in ids if group(ds, c) in a.group]
    if a.limit:
        ids = ids[: a.limit]
    if a.offline:
        if set_name == "scored" and not a.case:
            ids = []  # every row comes from the cache-or-deterministic pass below
        else:
            ids = [c for c in ids if (CACHE / set_name / f"{c}.json").exists()]

    results, failed = {}, []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        futs = {ex.submit(run_case, ds, c, set_name, a.force, a.no_llm, a.model, a.provider): c for c in ids}
        for i, f in enumerate(as_completed(futs), 1):
            c = futs[f]
            try:
                res = f.result()
                results[c] = res
                if set_name == "scored" and not a.no_llm:
                    write_trace(res)
                print(f"[{i}/{len(ids)}] {c} {res['source']} errors={len(res['verifier_errors'])} "
                      f"{res.get('seconds', 0)}s", flush=True)
            except Exception as e:  # keep going; the case is retried on the next run
                failed.append(c)
                print(f"[{i}/{len(ids)}] {c} FAILED {type(e).__name__}: {e}", flush=True)
    if set_name == "scored" and not a.case:
        # Every scored case gets a row: cached model plans first, else the deterministic plan.
        for c in all_ids:
            if c in results:
                continue
            p = CACHE / set_name / f"{c}.json"
            results[c] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else deterministic_result(ds, c)
            if not a.no_llm:
                write_trace(results[c])
        ids = all_ids
    ordered = [results[c] for c in ids if c in results]
    if a.out:
        out = Path(a.out)
    elif a.samples or set_name == "samples":
        out = CACHE_ROOT / "sample_run.csv"
    else:
        out = REPO_ROOT / "output.csv"
    if set_name == "scored" and not a.case and len(ordered) != len(ds.requests):
        out = CACHE_ROOT / "partial_output.csv"
        print(f"Only {len(ordered)}/{len(ds.requests)} cases done; wrote {out} instead of output.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    write_csv(out, ordered)
    src = {}
    for r in ordered:
        src[r["source"]] = src.get(r["source"], 0) + 1
    print(f"wrote {out} rows={len(ordered)} failed={len(failed)} sources={src} in {time.time()-t0:.0f}s")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())

"""Smoke test for the models the agent will use.

Checks, before any real build work depends on them:
  1. DeepSeek (OpenCode endpoint): a tool call round trip on real dataset records.
  2. DeepSeek: image reading on creatives whose correct answer is known.
  3. DeepSeek: a burst of short calls to see rate limits and latency.
  4. Gemini: reading one mp4 directly, described by the segment bounds from
     video_segment_metrics.

Standard library only. Keys are read from the environment or from `.env` at the
repository root (see `.env.example`). Nothing secret is printed or saved.

Usage (from the repository root):
    python code/smoke_test.py --dry-run          # check the dataset lookups, no API calls
    python code/smoke_test.py                    # run every check
    python code/smoke_test.py --only deepseek    # or: gemini, images, rate, tools
    python code/smoke_test.py --burst 30 --workers 6
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "dataset"
REPORT_DIR = ROOT / ".cache" / "smoke"

DEFAULTS = {
    "OPENCODE_BASE_URL": "https://opencode.ai/inference/openai/v1",
    "AGENT_MODEL": "deepseek-v4.1-flash-free",
    "GEMINI_MODEL": "gemini-3.5-flash",
}

# Image checks. The expected words were read off the images by a person; they
# are test fixtures for this smoke test only, never used by the agent.
IMAGE_CASES = [
    {
        "name": "amul ad_71: copy says Nashik, image names another city",
        "path": "media/amul/nashik-scooping-parlour-1931441694681199.jpg",
        "question": "Transcribe the full street address printed in this ad, then name the city it is in.",
        "expect_any": ["sambhajinagar", "waluj"],
    },
    {
        "name": "amul: Parbhani parlour address",
        "path": "media/amul/parbhani-parlour-1705825387657865.jpg",
        "question": "Transcribe the full street address printed in this ad, then name the city it is in.",
        "expect_any": ["parbhani"],
    },
    {
        "name": "apple: product image with no text",
        "path": "media/apple/android-trade-in-1059952120380116.jpg",
        "question": "What product is shown, which brand marks are visible, and is there any printed text? Answer briefly.",
        "expect_any": ["iphone", "apple"],
    },
]

# Video check: the Starbucks pickup video behind delivery_03. The worked sample
# cites a phone shot with "Order ahead in the app" at 00:03-00:04.
VIDEO_DELIVERY = "delivery_03"
VIDEO_EXPECT_ANY = ["order ahead"]


# ---------------------------------------------------------------- environment

def load_env() -> dict:
    env = dict(DEFAULTS)
    dotenv = ROOT / ".env"
    if dotenv.exists():
        for line in dotenv.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"').strip("'")
    for key in list(DEFAULTS) + ["OPENCODE_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"]:
        if os.environ.get(key):
            env[key] = os.environ[key]
    env.setdefault("GOOGLE_API_KEY", env.get("GEMINI_API_KEY", ""))
    return env


def db(name: str) -> sqlite3.Connection:
    conn = sqlite3.connect(DATASET / f"{name}.sqlite")
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------- HTTP

class Usage:
    def __init__(self):
        self.by_model: dict[str, dict] = {}

    def add(self, model: str, prompt: int, completion: int):
        row = self.by_model.setdefault(model, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
        row["calls"] += 1
        row["input_tokens"] += prompt or 0
        row["output_tokens"] += completion or 0


USAGE = Usage()


def post_json(url: str, body: dict, headers: dict, timeout: int = 180) -> tuple[int, dict, dict, float]:
    data = json.dumps(body).encode("utf-8")
    # Cloudflare in front of the OpenCode endpoint rejects urllib's default
    # User-Agent with "error code: 1010", so send a plain client name.
    base_headers = {"Content-Type": "application/json", "User-Agent": "campaign-agent/0.1"}
    req = urllib.request.Request(url, data=data, headers={**base_headers, **headers})
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return resp.status, payload, dict(resp.headers), time.perf_counter() - start
    except urllib.error.HTTPError as err:
        text = err.read().decode("utf-8", "replace")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {"raw": text[:500]}
        return err.code, payload, dict(err.headers or {}), time.perf_counter() - start
    except (urllib.error.URLError, TimeoutError) as err:
        return 0, {"error": str(err)}, {}, time.perf_counter() - start


def chat(env: dict, messages: list, tools: list | None = None, max_tokens: int = 1500) -> tuple[int, dict, dict, float]:
    body = {"model": env["AGENT_MODEL"], "messages": messages, "temperature": 0, "max_tokens": max_tokens}
    if tools:
        body["tools"] = tools
    status, payload, headers, secs = post_json(
        env["OPENCODE_BASE_URL"].rstrip("/") + "/chat/completions",
        body,
        {"Authorization": f"Bearer {env['OPENCODE_API_KEY']}"},
    )
    usage = payload.get("usage") or {}
    if status == 200:
        USAGE.add(env["AGENT_MODEL"], usage.get("prompt_tokens"), usage.get("completion_tokens"))
    return status, payload, headers, secs


def message_text(payload: dict) -> str:
    try:
        return payload["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError):
        return ""


def rate_headers(headers: dict) -> dict:
    return {k: v for k, v in headers.items() if "ratelimit" in k.lower() or k.lower() == "retry-after"}


def short_error(status: int, payload: dict) -> str:
    return f"HTTP {status}: {json.dumps(payload, ensure_ascii=False)[:300]}"


# ---------------------------------------------------------------- checks

def check_tools(env: dict) -> dict:
    """Ask a question the model can only answer by calling the tool."""
    tools = [{
        "type": "function",
        "function": {
            "name": "get_ad_limits",
            "description": "Return every spend limit record for one ad, with reason and dates.",
            "parameters": {
                "type": "object",
                "properties": {"ad_id": {"type": "string", "description": "Ad ID such as ad_12"}},
                "required": ["ad_id"],
            },
        },
    }]

    def run_tool(ad_id: str) -> list:
        rows = db("ad_limits").execute("select * from ad_limits where ad_id = ?", (ad_id,)).fetchall()
        return [dict(r) for r in rows]

    messages = [
        {"role": "system", "content": "You are a media buyer. Use tools for every fact. Answer in one or two sentences."},
        {"role": "user", "content": "Can ad_71 take any additional spend? Cite the limit ID and its reason."},
    ]
    status, payload, _, secs1 = chat(env, messages, tools)
    if status != 200:
        return {"ok": False, "detail": short_error(status, payload)}
    msg = payload["choices"][0]["message"]
    calls = msg.get("tool_calls") or []
    if not calls:
        return {"ok": False, "detail": "model answered without calling the tool: " + (msg.get("content") or "")[:200]}
    messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
    asked, returned_ids = [], set()
    for call in calls:
        args = json.loads(call["function"].get("arguments") or "{}")
        asked.append(args.get("ad_id"))
        rows = run_tool(args.get("ad_id", ""))
        returned_ids.update(r["limit_id"] for r in rows)
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(rows)})
    status, payload, _, secs2 = chat(env, messages, tools)
    if status != 200:
        return {"ok": False, "detail": short_error(status, payload)}
    answer = message_text(payload)
    # ad_71 has several limit records; pass if the tool was used and the answer cites one of them.
    ok = "ad_71" in asked and any(lid in answer for lid in returned_ids)
    return {"ok": ok, "tool_args": asked, "answer": answer[:400], "seconds": round(secs1 + secs2, 1)}


def check_images(env: dict) -> list:
    results = []
    for case in IMAGE_CASES:
        b64 = base64.b64encode((DATASET / case["path"]).read_bytes()).decode("ascii")
        messages = [{"role": "user", "content": [
            {"type": "text", "text": case["question"]},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]}]
        status, payload, _, secs = chat(env, messages, max_tokens=600)
        if status != 200:
            results.append({"name": case["name"], "ok": False, "detail": short_error(status, payload)})
            continue
        answer = message_text(payload)
        ok = any(word in answer.lower() for word in case["expect_any"])
        results.append({"name": case["name"], "ok": ok, "answer": answer[:400], "seconds": round(secs, 1)})
    return results


def check_rate(env: dict, burst: int, workers: int) -> dict:
    def one(i: int):
        status, payload, headers, secs = chat(
            env, [{"role": "user", "content": f"Reply with the number {i} and nothing else."}], max_tokens=20)
        return status, secs, rate_headers(headers), (None if status == 200 else short_error(status, payload))

    start = time.perf_counter()
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(one, range(burst)))
    wall = time.perf_counter() - start
    statuses: dict[str, int] = {}
    for status, *_ in rows:
        statuses[str(status)] = statuses.get(str(status), 0) + 1
    latencies = sorted(r[1] for r in rows if r[0] == 200)
    return {
        "ok": statuses.get("200", 0) == burst,
        "calls": burst,
        "workers": workers,
        "statuses": statuses,
        "wall_seconds": round(wall, 1),
        "latency_p50": round(latencies[len(latencies) // 2], 2) if latencies else None,
        "latency_max": round(latencies[-1], 2) if latencies else None,
        "rate_limit_headers": next((r[2] for r in rows if r[2]), {}),
        "first_error": next((r[3] for r in rows if r[3]), None),
    }


def video_target() -> tuple[Path, list]:
    ad_id = db("delivery_report").execute(
        "select ad_id from delivery_report where delivery_id = ?", (VIDEO_DELIVERY,)).fetchone()["ad_id"]
    media = db("ads").execute("select media_path from ads where ad_id = ?", (ad_id,)).fetchone()["media_path"]
    segments = [dict(r) for r in db("video_segment_metrics").execute(
        "select segment_report_id, segment_start_ms, segment_end_ms from video_segment_metrics "
        "where delivery_id = ? order by segment_start_ms", (VIDEO_DELIVERY,))]
    return DATASET / media, segments


def check_gemini_video(env: dict) -> dict:
    path, segments = video_target()
    bounds = "\n".join(f"- {s['segment_report_id']}: {s['segment_start_ms']} ms to {s['segment_end_ms']} ms" for s in segments)
    prompt = (
        "Describe this ad video for a media buyer. For each segment below (milliseconds from the start of the video), "
        "give the scene, any on-screen text quoted exactly, any spoken words, and whether the product or a call to "
        "action appears. Return JSON: a list of objects with segment_report_id, scene, on_screen_text, audio, "
        f"product_or_cta.\nSegments:\n{bounds}"
    )
    body = {
        "contents": [{"parts": [
            {"inline_data": {"mime_type": "video/mp4", "data": base64.b64encode(path.read_bytes()).decode("ascii")}},
            {"text": prompt},
        ]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{env['GEMINI_MODEL']}:generateContent"
    status, payload, _, secs = post_json(url, body, {"x-goog-api-key": env["GOOGLE_API_KEY"]})
    if status != 200:
        return {"ok": False, "detail": short_error(status, payload)}
    meta = payload.get("usageMetadata", {})
    USAGE.add(env["GEMINI_MODEL"], meta.get("promptTokenCount"), meta.get("candidatesTokenCount"))
    try:
        text = "".join(p.get("text", "") for p in payload["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError):
        return {"ok": False, "detail": "no text in response: " + json.dumps(payload)[:300]}
    ok = any(word in text.lower() for word in VIDEO_EXPECT_ANY)
    return {"ok": ok, "video": str(path.relative_to(DATASET)), "segments": len(segments),
            "answer": text[:900], "seconds": round(secs, 1)}


# ---------------------------------------------------------------- main

def dry_run() -> int:
    print("Dry run: dataset lookups only, no API calls.")
    for case in IMAGE_CASES:
        p = DATASET / case["path"]
        print(f"  image  {'OK ' if p.exists() else 'MISSING'} {case['path']} ({p.stat().st_size // 1024} KB)")
    path, segments = video_target()
    print(f"  video  {'OK ' if path.exists() else 'MISSING'} {path.relative_to(DATASET)} "
          f"({path.stat().st_size // 1024} KB), segments: "
          + ", ".join(f"{s['segment_start_ms']}-{s['segment_end_ms']}" for s in segments))
    rows = db("ad_limits").execute("select limit_id, max_spend_usd, reason from ad_limits where ad_id='ad_71'").fetchall()
    print(f"  tool   ad_limits for ad_71: {[dict(r) for r in rows]}")
    env = load_env()
    print(f"  env    OPENCODE_API_KEY {'set' if env.get('OPENCODE_API_KEY') else 'MISSING'}, "
          f"GOOGLE_API_KEY {'set' if env.get('GOOGLE_API_KEY') else 'MISSING'}, "
          f"AGENT_MODEL={env['AGENT_MODEL']}, GEMINI_MODEL={env['GEMINI_MODEL']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only", choices=["deepseek", "tools", "images", "rate", "gemini"])
    parser.add_argument("--burst", type=int, default=20)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    if args.dry_run:
        return dry_run()

    env = load_env()
    want = {args.only} if args.only else {"tools", "images", "rate", "gemini"}
    if args.only == "deepseek":
        want = {"tools", "images", "rate"}
    report: dict = {"agent_model": env["AGENT_MODEL"], "gemini_model": env["GEMINI_MODEL"]}

    if want & {"tools", "images", "rate"} and not env.get("OPENCODE_API_KEY"):
        print("OPENCODE_API_KEY is missing: skipping the DeepSeek checks. Put it in .env (see .env.example).")
        want -= {"tools", "images", "rate"}
    if "gemini" in want and not env.get("GOOGLE_API_KEY"):
        print("GOOGLE_API_KEY is missing: skipping the Gemini check. Put it in .env (see .env.example).")
        want.discard("gemini")

    if "tools" in want:
        print("[deepseek] tool call round trip ...")
        report["tools"] = check_tools(env)
        print("   ", "PASS" if report["tools"]["ok"] else "FAIL", json.dumps(report["tools"], ensure_ascii=False))
    if "images" in want:
        print("[deepseek] image reading ...")
        report["images"] = check_images(env)
        for r in report["images"]:
            print("   ", "PASS" if r["ok"] else "FAIL", r["name"], "->", (r.get("answer") or r.get("detail", ""))[:200].replace("\n", " "))
    if "rate" in want:
        print(f"[deepseek] burst of {args.burst} calls with {args.workers} workers ...")
        report["rate"] = check_rate(env, args.burst, args.workers)
        print("   ", "PASS" if report["rate"]["ok"] else "WARN", json.dumps(report["rate"], ensure_ascii=False))
    if "gemini" in want:
        print("[gemini] direct mp4 reading ...")
        report["gemini_video"] = check_gemini_video(env)
        g = report["gemini_video"]
        print("   ", "PASS" if g["ok"] else "FAIL", (g.get("answer") or g.get("detail", ""))[:600])

    report["usage"] = USAGE.by_model
    print("Token usage:", json.dumps(USAGE.by_model))
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / f"report-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report saved to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""One-time creative description pass (Gemini), cached per media file and fanned out per ad.

    python code/campaigns/media.py            # describe every image and video not yet cached
Keys come from the environment or `.env` at the repository root (GOOGLE_API_KEY, GEMINI_MODEL).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from campaigns.data import CACHE_ROOT, DATASET, REPO_ROOT, load
else:
    from .data import CACHE_ROOT, DATASET, REPO_ROOT, load

CACHE = CACHE_ROOT / "media"
FILES = CACHE / "files"
USAGE_LOG = CACHE_ROOT / "usage_media.jsonl"

IMAGE_PROMPT = (
    "You describe an ad image for a media buyer who must decide what to fund. Return JSON with keys: "
    "scene (one or two sentences), subjects (list), product (string), text_elements (list of objects with "
    "text quoted exactly, role such as headline/address/price/cta/logo/legal, and vertical_position_pct: the "
    "approximate distance from the top edge to the text's centre as a percent of image height), "
    "cta (string or null), locations_or_addresses (list of exact strings), notable_details (list of details that "
    "could matter for eligibility, accuracy or a creative test)."
)
VIDEO_PROMPT = (
    "You describe an ad video for a media buyer. Times are milliseconds from the start of this original video. "
    "Return JSON with keys: duration_ms, opening (what the first seconds show), product_first_shown_ms, "
    "cta_first_shown_ms, shots (list of objects: start_ms, end_ms, scene, on_screen_text quoted exactly, audio or "
    "spoken words), segments (for each requested segment below: segment_ids, start_ms, end_ms, what is on screen, "
    "on_screen_text, whether the product or a call to action appears), notable_details (list).\n"
    "Requested segments:\n{segments}"
)


def load_env() -> dict:
    env = {"GEMINI_MODEL": "gemini-3.5-flash"}
    p = REPO_ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if v.strip():
                    env[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GEMINI_MODEL"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    env.setdefault("GOOGLE_API_KEY", env.get("GEMINI_API_KEY", ""))
    return env


def gemini(env: dict, mime: str, data: bytes, prompt: str, tries: int = 5) -> tuple[dict, dict]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{env['GEMINI_MODEL']}:generateContent"
    body = json.dumps({
        "contents": [{"parts": [{"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}},
                                {"text": prompt}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }).encode()
    for i in range(tries):
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json",
                                                              "x-goog-api-key": env["GOOGLE_API_KEY"]})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                payload = json.loads(r.read())
            text = "".join(p.get("text", "") for p in payload["candidates"][0]["content"]["parts"])
            return json.loads(text), payload.get("usageMetadata", {})
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 503) and i < tries - 1:
                time.sleep(15 * (i + 1))
                continue
            raise RuntimeError(f"Gemini HTTP {e.code}") from None
        except (json.JSONDecodeError, KeyError, IndexError):
            if i < tries - 1:
                continue
            raise
    raise RuntimeError("Gemini: retries exhausted")


CLAUDE_IMAGE_SYSTEM = "You describe ad images for a media buyer. Reply with one JSON object only, no prose, no code fence."


def claude_images(paths: list[Path], prompt: str, model: str = "haiku", tries: int = 2) -> tuple[dict, dict]:
    """Describe one or more images with `claude -p` (Claude login, tools off, customizations off).

    Images go in as base64 content blocks through --input-format stream-json, so no file tool is needed.
    """
    content = []
    for i, p in enumerate(paths, 1):
        mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
        if len(paths) > 1:
            content.append({"type": "text", "text": f"Image {i} of {len(paths)} ({p.name}):"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": mime,
                                                    "data": base64.b64encode(p.read_bytes()).decode()}})
    content.append({"type": "text", "text": prompt + ("\nThis creative is a carousel: describe each image in order "
                                                      "under key images (list), plus the shared keys."
                                                      if len(paths) > 1 else "")})
    msg = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
    exe = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"
    cmd = [exe, "-p", "--model", model, "--tools", "", "--safe-mode", "--no-session-persistence",
           "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--system-prompt", CLAUDE_IMAGE_SYSTEM]
    last = None
    for _ in range(tries):
        r = subprocess.run(cmd, input=msg, capture_output=True, encoding="utf-8", errors="replace",
                           cwd=tempfile.gettempdir(), timeout=300, shell=os.name == "nt")
        events = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]
        fin = next((e for e in events if e.get("type") == "result"), None)
        if not fin or fin.get("is_error"):
            last = (fin or {}).get("result") or r.stderr[-300:]
            continue
        text = fin.get("result") or ""
        u = fin.get("usage") or {}
        usage = {"promptTokenCount": (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                 + (u.get("cache_read_input_tokens") or 0),
                 "candidatesTokenCount": u.get("output_tokens") or 0,
                 "cost": fin.get("total_cost_usd") or 0,
                 "model": next(iter(fin.get("modelUsage") or {}), model)}
        body = text[text.find("{"): text.rfind("}") + 1]
        try:
            return json.loads(body), usage
        except json.JSONDecodeError:
            last = "no JSON in reply"
    raise RuntimeError(f"claude image description failed: {str(last)[:200]}")


def describe_file(env: dict, rel: str, segments: list[dict]) -> dict:
    key = hashlib.sha1(rel.encode()).hexdigest()[:16]
    out = FILES / f"{key}.json"
    if out.exists():
        return json.loads(out.read_text(encoding="utf-8"))
    data = (DATASET / rel).read_bytes() if rel.lower().endswith(".mp4") else b""
    if rel.lower().endswith(".mp4"):
        segs = "\n".join(f"- {s['ids']}: {s['start']} to {s['end']} ms" for s in segments) or "- none"
        desc, usage = gemini(env, "video/mp4", data, VIDEO_PROMPT.format(segments=segs))
        kind = "video"
    elif env.get("IMAGE_PROVIDER") == "claude":
        files = [DATASET / f.strip() for f in rel.splitlines() if f.strip()]
        desc, usage = claude_images(files, IMAGE_PROMPT, model=env.get("CLAUDE_IMAGE_MODEL", "haiku"))
        kind = "image" if len(files) == 1 else "carousel"
    else:
        mime = "image/png" if rel.lower().endswith(".png") else "image/jpeg"
        desc, usage = gemini(env, mime, data, IMAGE_PROMPT)
        kind = "image"
    used_model = usage.get("model") or env["GEMINI_MODEL"]
    res = {"media_path": rel, "kind": kind, "model": used_model, "description": desc}
    FILES.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(USAGE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"model": used_model, "media_path": rel,
                            "input_tokens": usage.get("promptTokenCount", 0),
                            "output_tokens": usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0),
                            "cost_usd_equivalent": usage.get("cost", 0)})
                + "\n")
    return res


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--images-with", choices=["gemini", "claude"], default="gemini")
    ap.add_argument("--only", choices=["images", "videos", "all"], default="all")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    env = load_env()
    env["IMAGE_PROVIDER"] = args.images_with
    if args.only != "images" and not env.get("GOOGLE_API_KEY"):
        print("GOOGLE_API_KEY missing (see .env.example)")
        return 1
    ds = load()
    by_file: dict[str, list[str]] = {}
    for a in ds.ads.values():
        if a["media_path"]:
            by_file.setdefault(a["media_path"], []).append(a["ad_id"])
    segs_by_file: dict[str, dict] = {}
    for rel, ads in by_file.items():
        seen = {}
        for d in ds.deliveries.values():
            if d["ad_id"] in ads:
                for s in ds.segments_by_delivery[d["delivery_id"]]:
                    k = (s["segment_start_ms"], s["segment_end_ms"])
                    seen.setdefault(k, []).append(s["segment_report_id"])
        segs_by_file[rel] = [{"start": k[0], "end": k[1], "ids": v} for k, v in sorted(seen.items())]

    def work(rel):
        try:
            res = describe_file(env, rel, segs_by_file[rel])
            for ad in by_file[rel]:
                (CACHE / f"{ad}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
            return rel, "ok"
        except Exception as e:
            return rel, f"error {e}"

    CACHE.mkdir(parents=True, exist_ok=True)
    todo = sorted(by_file, key=lambda r: not r.endswith(".mp4"))
    if args.only == "images":
        todo = [r for r in todo if not r.lower().endswith(".mp4")]
    elif args.only == "videos":
        todo = [r for r in todo if r.lower().endswith(".mp4")]
    if args.limit:
        todo = todo[: args.limit]
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for rel, st in ex.map(work, todo):
            print(st, rel.replace("\n", " | "), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

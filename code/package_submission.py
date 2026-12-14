"""Stage and zip code.zip at the checkout root (see SUBMISSION.md).

    python code/package_submission.py            # stage, scan for secrets, zip, self-test
    python code/package_submission.py --no-test  # skip the extract-and-rerun check
    python code/package_submission.py --transcript  # also log.txt + Claude Code traces -> chat_transcript.zip

Stages code/ (without __pycache__) plus the cache snapshot behind the submitted run (model plans,
media descriptions, media usage log) into submission-stage/, refuses to zip if anything looks like a
key, writes a fresh code.zip (an older one is moved to code.prev.zip), then extracts it next to a copy
of the dataset and checks that `python code/main.py --offline` regenerates output.csv byte for byte.
"""
from __future__ import annotations

import argparse
import filecmp
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

CODE = Path(__file__).resolve().parent
ROOT = CODE.parent
STAGE = ROOT / "submission-stage"
CACHE = ROOT / ".cache"
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".venv", "venv", "node_modules", "cache"}
SECRET = re.compile(r"AIza[0-9A-Za-z_\-]{30,}|sk-[A-Za-z0-9_\-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY|"
                    r"(?:API_KEY|TOKEN|SECRET)[ \t]*=[ \t]*['\"]?[A-Za-z0-9_\-]{16,}")


def copy_tree(src: Path, dst: Path) -> None:
    for p in src.rglob("*"):
        rel = p.relative_to(src)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]) or (p.is_dir() and p.name in SKIP_DIRS):
            continue
        if p.is_file() and p.suffix not in (".pyc",) and p.name != ".env":
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst / rel)


def stage() -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir()
    copy_tree(CODE, STAGE)
    shutil.copy2(ROOT / ".env.example", STAGE / ".env.example")
    cache = STAGE / "cache"
    copy_tree(CACHE / "media", cache / "media")
    copy_tree(CACHE / "plans" / "scored", cache / "plans" / "scored")
    if (CACHE / "usage_media.jsonl").exists():
        shutil.copy2(CACHE / "usage_media.jsonl", cache / "usage_media.jsonl")


def scan() -> list[str]:
    hits = []
    for p in STAGE.rglob("*"):
        if p.is_file() and p.suffix in (".py", ".md", ".json", ".jsonl", ".txt", ".example", ".csv", ""):
            m = SECRET.search(p.read_text(encoding="utf-8", errors="replace"))
            if m:
                hits.append(f"{p.relative_to(STAGE)}: {m.group(0)[:12]}...")
    return hits


def make_zip() -> Path:
    out = ROOT / "code.zip"
    if out.exists():
        out.replace(ROOT / "code.prev.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(STAGE.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(STAGE).as_posix())
    return out


def self_test(zpath: Path) -> bool:
    tmp = Path(tempfile.mkdtemp(prefix="codezip-test-"))
    try:
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
            assert not any(n.endswith(".zip") for n in names), "nested zip"
            for need in ("README.md", "main.py", "requirements.txt", "evaluation/evaluation.md",
                         "evaluation/usage_report.md", "runtime/campaign-planner.md"):
                assert need in names, f"missing {need}"
            z.extractall(tmp / "code")
        shutil.copytree(ROOT / "dataset", tmp / "dataset")
        r = subprocess.run([sys.executable, str(tmp / "code" / "main.py"), "--offline"], cwd=tmp,
                           capture_output=True, text=True)
        print(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-500:])
        same = filecmp.cmp(tmp / "output.csv", ROOT / "output.csv", shallow=False)
        print("extracted zip regenerates output.csv:", "IDENTICAL" if same else "DIFFERENT")
        return same
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@(?:gmail|yahoo|outlook|hotmail|icloud)\.com")


def transcript() -> None:
    """agent-trace/ (Claude Code sessions of this checkout, emails redacted) -> agent-trace.zip ->
    chat_transcript.zip with log.txt at the root. Close or finish the sessions first."""
    proj = Path.home() / ".claude" / "projects" / re.sub(r"[:\\/]", "-", str(ROOT))
    dst = ROOT / "agent-trace" / "claude-code"
    if dst.parent.exists():
        shutil.rmtree(dst.parent)
    dst.mkdir(parents=True)
    redacted = 0
    for p in proj.rglob("*"):
        rel = p.relative_to(proj)
        if not p.is_file() or rel.parts[0] == "memory":
            continue
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        text = p.read_text(encoding="utf-8", errors="surrogateescape")
        new, k = EMAIL.subn("[redacted-email]", text)
        redacted += k
        (dst / rel).write_text(new, encoding="utf-8", errors="surrogateescape", newline="")
    at = ROOT / "agent-trace.zip"
    with zipfile.ZipFile(at, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted((ROOT / "agent-trace").rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(ROOT / "agent-trace").as_posix())
    ct = ROOT / "chat_transcript.zip"
    with zipfile.ZipFile(ct, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(ROOT / "log.txt", "log.txt")
        z.write(at, "agent-trace.zip")
    print(f"wrote {ct}: log.txt + agent-trace.zip ({len(zipfile.ZipFile(at).namelist())} files from {proj.name}, "
          f"{redacted} email occurrences redacted)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-test", action="store_true")
    ap.add_argument("--transcript", action="store_true", help="also build chat_transcript.zip")
    a = ap.parse_args()
    if a.transcript:
        transcript()
    stage()
    hits = scan()
    if hits:
        print("possible secrets, not zipping:\n  " + "\n  ".join(hits))
        return 1
    z = make_zip()
    n = len(zipfile.ZipFile(z).namelist())
    print(f"wrote {z} ({z.stat().st_size / 1e6:.1f} MB, {n} files)")
    if not a.no_test and not self_test(z):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

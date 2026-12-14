"""Run one model call through OpenCode in an isolated runtime and parse its JSON event stream.

Isolation: the runtime directory lives outside the repository, OpenCode runs with --standalone and
a private XDG_CONFIG_HOME, so neither the repository's AGENTS.md nor any global OpenCode
instructions reach the agent. OpenCode's default tool set stays on because the free gateway
only serves the OpenCode client; the prompt tells the agent not to call tools.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

RUNTIME_SRC = Path(__file__).resolve().parents[1] / "runtime"
RUNTIME_DIR = Path(tempfile.gettempdir()) / "campaign-agent-runtime"
DEFAULT_MODEL = os.environ.get("AGENT_MODEL_OPENCODE", "opencode/deepseek-v4.1-flash-free")


class FreeLimitError(RuntimeError):
    pass


def prepare_runtime() -> Path:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("opencode.json", "campaign-planner.md"):
        shutil.copy2(RUNTIME_SRC / name, RUNTIME_DIR / name)
    (RUNTIME_DIR / "xdg").mkdir(exist_ok=True)
    (RUNTIME_DIR / "inbox").mkdir(exist_ok=True)
    return RUNTIME_DIR


def opencode_bin() -> str:
    return shutil.which("opencode") or shutil.which("opencode.cmd") or "opencode"


def run_opencode(message: str, attachment: str | None = None, model: str | None = None,
                 agent: str = "campaign-planner", timeout: int = 300) -> dict:
    """Return {"text", "events", "usage": {...}, "seconds", "error"}."""
    rt = prepare_runtime()
    cmd = [opencode_bin(), "run", "--standalone", "--agent", agent, "--format", "json", "--archived"]
    if model:
        cmd += ["--model", model]
    att_path = None
    if attachment is not None:
        att_path = rt / "inbox" / f"bundle-{uuid.uuid4().hex[:10]}.json"
        att_path.write_text(attachment, encoding="utf-8")
        cmd += ["--file", str(att_path)]
    cmd.append(message)
    env = dict(os.environ)
    env["XDG_CONFIG_HOME"] = str(rt / "xdg")
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=rt, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, encoding="utf-8", errors="replace", shell=os.name == "nt")
        stdout, stderr = proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as e:
        stdout, stderr = (e.stdout or ""), "timeout"
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
    finally:
        if att_path and att_path.exists():
            att_path.unlink()
    secs = round(time.time() - t0, 1)
    events, texts, err = [], [], None
    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost": 0.0}
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        events.append(e)
        p = e.get("part") or {}
        if e.get("type") == "text":
            texts.append(p.get("text") or "")
        elif e.get("type") == "step_finish":
            tok = p.get("tokens") or {}
            usage["calls"] += 1
            usage["input_tokens"] += tok.get("input") or 0
            usage["output_tokens"] += tok.get("output") or 0
            usage["reasoning_tokens"] += tok.get("reasoning") or 0
            usage["cost"] += p.get("cost") or 0
        elif e.get("type") == "error":
            err = e.get("error") or {"message": "unknown error"}
    if err is None and not texts:
        err = {"message": f"no text output; stderr: {stderr[-500:]}"}
    tools_called = [((e.get("part") or {}).get("tool")) for e in events if e.get("type") == "tool_use"]
    return {"text": "\n".join(texts), "events": events, "usage": usage, "seconds": secs, "error": err,
            "tools_called": tools_called, "model": model or DEFAULT_MODEL}


def extract_json(text: str) -> dict | None:
    m = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    cands = m or [text[text.find("{"): text.rfind("}") + 1]] if "{" in text else m
    for c in reversed(cands or []):
        try:
            v = json.loads(c)
            if isinstance(v, dict):
                return v
        except json.JSONDecodeError:
            continue
    return None


# --------------------------------------------------------------------------- Claude Code CLI
CLAUDE_RUNTIME = Path(tempfile.gettempdir()) / "campaign-agent-claude"
CLAUDE_MODEL = os.environ.get("AGENT_MODEL_CLAUDE", "haiku")


def claude_bin() -> str:
    return os.environ.get("CLAUDE_BIN") or shutil.which("claude") or shutil.which("claude.cmd") or "claude"


def run_claude(message: str, attachment: str | None = None, model: str | None = None, timeout: int = 300,
               system_prompt_file: Path | None = None) -> dict:
    """One headless `claude -p` call on the user's Claude login, tools off, customizations off.

    The bundle goes in on stdin with the message. --safe-mode keeps CLAUDE.md files, skills, hooks
    and MCP servers out; the run happens in a temp directory outside the repository.
    """
    CLAUDE_RUNTIME.mkdir(parents=True, exist_ok=True)
    prompt_file = system_prompt_file or (RUNTIME_SRC / "campaign-planner.md")
    cmd = [claude_bin(), "-p", "--model", model or CLAUDE_MODEL, "--tools", "", "--safe-mode",
           "--no-session-persistence", "--output-format", "json",
           "--system-prompt-file", str(prompt_file)]
    stdin = message if attachment is None else f"{message}\n\nEvidence bundle (JSON):\n{attachment}"
    t0 = time.time()
    err = None
    try:
        proc = subprocess.run(cmd, cwd=CLAUDE_RUNTIME, input=stdin, capture_output=True, timeout=timeout,
                              encoding="utf-8", errors="replace", shell=os.name == "nt")
        out = proc.stdout
    except subprocess.TimeoutExpired:
        out, err = "", {"message": "timeout"}
    secs = round(time.time() - t0, 1)
    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost": 0.0,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    text, models = "", []
    try:
        d = json.loads(out[out.find("{"):]) if "{" in out else {}
    except json.JSONDecodeError:
        d = {}
    if d:
        text = d.get("result") or ""
        u = d.get("usage") or {}
        usage["calls"] = 1
        usage["input_tokens"] = ((u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                                 + (u.get("cache_read_input_tokens") or 0))
        usage["cache_read_input_tokens"] = u.get("cache_read_input_tokens") or 0
        usage["cache_creation_input_tokens"] = u.get("cache_creation_input_tokens") or 0
        usage["output_tokens"] = u.get("output_tokens") or 0
        usage["reasoning_tokens"] = (u.get("output_tokens_details") or {}).get("thinking_tokens") or 0  # part of output
        usage["cost"] = d.get("total_cost_usd") or 0.0  # API-equivalent estimate; billed to the subscription
        models = list((d.get("modelUsage") or {}).keys())
        if d.get("is_error"):
            err = {"message": text[:500] or d.get("subtype", "error")}
    elif err is None:
        err = {"message": f"no JSON output; stdout: {out[-300:]}"}
    low = (text or json.dumps(err or {})).lower()
    if err and ("limit" in low and ("usage" in low or "reached" in low)):
        err["type"] = "usage-limit"
    return {"text": text, "events": [], "usage": usage, "seconds": secs, "error": err, "tools_called": [],
            "model": (models[0] if models else (model or CLAUDE_MODEL))}

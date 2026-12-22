"""Haiku calls through the Claude Code CLI, so it uses your existing login.

Runs with every tool, MCP server and setting switched off: form text comes from
the web, and the model can only return JSON that filler.py then validates."""

import asyncio
import json
import os
import shutil
from pathlib import Path

from . import config

EXTRA_PATH = ["~/.npm-global/bin", "~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"]


class LLMError(RuntimeError):
    pass


def _env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    extra = [str(Path(p).expanduser()) for p in EXTRA_PATH]
    env["PATH"] = os.pathsep.join([env.get("PATH", "/usr/bin:/bin"), *extra])
    return env


async def ask(system: str, prompt: str, schema: dict, effort: str = "low") -> tuple[dict, float]:
    """Returns (json result, list-price cost in USD)."""
    env = _env()
    exe = shutil.which("claude", path=env["PATH"])
    if not exe:
        raise LLMError("Claude Code (the `claude` command) isn't installed or on PATH")
    cwd = config.HOME / "empty"
    cwd.mkdir(exist_ok=True)
    args = [exe, "-p", "--model", config.MODEL, "--effort", effort, "--safe-mode", "--tools", "",
            "--strict-mcp-config", "--no-session-persistence", "--max-budget-usd", "0.10",
            "--output-format", "json", "--system-prompt", system, "--json-schema", json.dumps(schema)]
    error = ""
    for _ in range(2):
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), 120)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            error = "timed out"
            continue
        try:
            data = json.loads(out)
        except ValueError:
            error = (err or out).decode(errors="replace").strip()[-300:] or f"exit code {proc.returncode}"
            continue
        result = data.get("structured_output")
        if not data.get("is_error") and isinstance(result, dict):
            return result, float(data.get("total_cost_usd") or 0)
        error = str(data.get("result") or data.get("subtype") or "no result")[:300]
        if "login" in error.lower() or "authenticat" in error.lower():
            raise LLMError("Claude Code is signed out. Run `claude` in a terminal and use /login")
    raise LLMError(f"Claude call failed: {error}")

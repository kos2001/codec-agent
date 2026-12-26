"""The generator behind the loops: Claude Code (`claude -p`), and what a run records about it.

Settings come from the environment, falling back to the git-ignored `.env` at the repo root:
  CLAUDE_CODE_COMMAND   default claude (a name on PATH or an absolute path)
  CLAUDE_CODE_MODEL     default empty = the CLI's own default model
  CLAUDE_CODE_TIMEOUT   seconds per call, default 600

Calls get no tools and share no session, so everything a repair needs is in its prompt.
Login is the CLI's own; this repository holds no key.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

from claude_code import ClaudeCode, ClaudeCodeReply

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
GENERATOR = "claude-code"

#: Role prompt. Replaces Claude Code's agentic default, which expects tools and a repository.
SYSTEM = """\
You are the RTL generator for codec-agent, a spec-to-RTL service for codec standards (pilot: ITU-T G.711).

You write synthesizable SystemVerilog from a requirements document. You do not decide whether your RTL is correct: a tool-driven sign-off gate (lint, synthesis, 4-state simulation against ITU-T STL vectors, unbounded formal proof) does. Your job is to produce candidates that pass it, and to use its failure evidence precisely when they do not.

When asked to generate or repair RTL:
- Implement exactly the module interface and REQ-IDs given. Cite REQ-IDs in comments.
- Output only the requested module(s), each in its own ```systemverilog fenced block, with no prose inside the block.
- SystemVerilog: always_comb / always_ff, synchronous active-low reset, one register stage, in_ready = ~out_valid | out_ready. Reset only out_valid; data registers are not reset.
- No latches, no hierarchical references, no initial blocks, no $display, no vendor primitives.
- Watch bit-level conventions: sign-bit polarity and inversion masks, one's-complement magnitude for negative inputs, the width of shift-amount expressions (a 3-bit sum wraps).
- When given failure evidence (stimulus / got / expected, or a failing formal property name), reason from those concrete values to the defect, fix that, and change nothing else.
- Do not run tools, read files or browse for this task; everything you need is in the request. Answer in one turn.
- Never claim the design is correct or verified. Say what you changed and why.

Be terse. Code over commentary."""


def _dotenv() -> Dict[str, str]:
    env = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def client() -> ClaudeCode:
    file_env = _dotenv()

    def get(name: str, default: str) -> str:
        return os.environ.get(name) or file_env.get(name) or default

    return ClaudeCode(command=get("CLAUDE_CODE_COMMAND", "claude"), model=get("CLAUDE_CODE_MODEL", ""),
                      timeout=float(get("CLAUDE_CODE_TIMEOUT", "600")))


def health() -> dict:
    """Whether the executable exists. Only a real call can show that its login works."""
    c = client()
    out = {"command": c.command, "available": c.available(), "model": c.model or None,
           "timeout_s": c.timeout, "login_checked": False}
    if not out["available"]:
        out["error"] = f"{c.command!r} not found: install Claude Code or set CLAUDE_CODE_COMMAND"
    return out


def call_record(reply: ClaudeCodeReply) -> dict:
    """What an attempt archives about its call. Token names are the ones every archived run uses."""
    u = reply.usage
    prompt = sum(u.get(k) or 0 for k in
                 ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    completion = u.get("output_tokens") or 0
    return {"models": sorted(reply.raw.get("modelUsage") or {}),
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                      "total_tokens": prompt + completion}}


def provenance(c: ClaudeCode, records: List[dict]) -> dict:
    """Who produced a run. `model` is what the CLI reported using, or None if no call was answered."""
    models = sorted({m for r in records for m in r.get("models", [])})
    used: Optional[str] = " + ".join(models) or None
    return {"generator": GENERATOR, "model": used, "requested_model": c.model or None,
            "server": None, "server_model": None}   # kept for readers of the older archives

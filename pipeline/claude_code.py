"""Runs the Claude Code CLI (`claude -p`) directly as this app's LLM.

Standard library only. Calls are isolated from the user's Claude Code settings, hooks, plugins and MCP
servers, and get no tools unless the caller names them. Authentication is the login of `claude` itself
(`claude auth login`); API keys in the environment are not passed on unless CLAUDE_CODE_USE_API_KEY=1.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ClaudeCodeError(RuntimeError):
    pass


def _environment() -> dict[str, str]:
    """The CLI prefers an inherited API key to its own login, so a stale key would fail every call.

    Keys are therefore withheld unless CLAUDE_CODE_USE_API_KEY=1.
    """
    if os.environ.get("CLAUDE_CODE_USE_API_KEY", "").strip().lower() in ("1", "true", "yes", "on"):
        return dict(os.environ)
    return {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}


@dataclass(frozen=True)
class ClaudeCodeReply:
    content: str
    raw: dict[str, Any] = field(default_factory=dict, repr=False)
    elapsed_s: float = 0.0

    @property
    def usage(self) -> dict[str, Any]:
        return self.raw.get("usage") or {}


@dataclass(frozen=True)
class ClaudeCode:
    command: str = "claude"
    model: str = ""  # empty: the CLI's default model
    timeout: float = 600.0
    tools: tuple[str, ...] = ()
    session_dir: Path | None = None  # required for multi-turn sessions; the CLI scopes them by directory

    def available(self) -> bool:
        """The executable exists. This does not prove that its login works."""
        return shutil.which(self.command) is not None

    def run(self, prompt: str, *, system: str = "", session: str | None = None) -> ClaudeCodeReply:
        """One turn. Calls sharing a `session` key continue the same conversation; None is stateless."""
        started = time.monotonic()
        if session is None:
            with tempfile.TemporaryDirectory() as directory:
                done = self._execute(prompt, system, ["--no-session-persistence"], directory)
        else:
            if self.session_dir is None:
                raise ValueError("session_dir is required for a session")
            self.session_dir.mkdir(parents=True, exist_ok=True)
            session_id = str(uuid.uuid5(uuid.NAMESPACE_URL, session))
            done = self._execute(prompt, system, ["--resume", session_id], self.session_dir)
            if done.returncode and "No conversation found" in done.stdout + done.stderr:
                done = self._execute(prompt, system, ["--session-id", session_id], self.session_dir)
        raw = self._parse(done)
        return ClaudeCodeReply(raw["result"].strip(), raw, time.monotonic() - started)

    async def run_async(self, prompt: str, *, system: str = "", session: str | None = None) -> ClaudeCodeReply:
        return await asyncio.to_thread(self.run, prompt, system=system, session=session)

    def _execute(self, prompt: str, system: str, session_args: list[str], cwd) -> subprocess.CompletedProcess:
        args = [
            self.command, "-p", "--output-format", "json", "--setting-sources", "", "--strict-mcp-config",
            "--system-prompt-snapshot", "off",  # a resumed session must use this call's system prompt
            "--disable-slash-commands", "--permission-mode", "dontAsk", "--tools", ",".join(self.tools),
            *session_args,
        ]
        if self.tools:
            args += ["--allowedTools", ",".join(self.tools)]
        if system:
            args += ["--system-prompt", system]
        if self.model:
            args += ["--model", self.model]
        try:
            return subprocess.run(args, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                  timeout=self.timeout, cwd=cwd, env=_environment())
        except subprocess.TimeoutExpired as exc:
            raise ClaudeCodeError(f"claude did not answer within {self.timeout:g}s") from exc
        except OSError as exc:
            raise ClaudeCodeError(f"cannot run {self.command!r}: {exc.strerror}") from exc

    @staticmethod
    def _parse(done: subprocess.CompletedProcess) -> dict[str, Any]:
        try:
            raw = json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            detail = (done.stderr or done.stdout).strip()[:300]
            raise ClaudeCodeError(f"claude exited {done.returncode} without JSON: {detail}") from exc
        result = raw.get("result") if isinstance(raw, dict) else None
        if done.returncode or not isinstance(result, str) or raw.get("is_error") or not result.strip():
            raise ClaudeCodeError(f"claude failed: {str(result or done.stderr or 'empty reply').strip()[:300]}")
        return raw

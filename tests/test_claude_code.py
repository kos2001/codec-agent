"""Exercises the client through a real executable that stands in for `claude`."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from claude_code import ClaudeCode, ClaudeCodeError  # noqa: E402


@pytest.fixture
def fake(tmp_path):
    """fake(reply, exit_code=0, sleep=0) -> command path; fake.calls() -> [{argv, stdin, cwd}]"""
    script = tmp_path / "claude"

    def make(reply, exit_code=0, sleep=0.0):
        body = reply if isinstance(reply, str) else json.dumps(reply)
        script.write_text(f"""#!{sys.executable}
import json, os, pathlib, sys, time
root = pathlib.Path({str(tmp_path)!r}); argv = sys.argv[1:]
with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps({{"argv": argv, "stdin": sys.stdin.read(), "cwd": os.getcwd(), "api_key": os.environ.get("ANTHROPIC_API_KEY")}}) + "\\n")
known = root / "sessions"; known.mkdir(exist_ok=True)
if "--resume" in argv and not (known / argv[argv.index("--resume") + 1]).exists():
    sys.exit("No conversation found with session ID: x")
if "--session-id" in argv:
    (known / argv[argv.index("--session-id") + 1]).touch()
time.sleep({sleep})
print({body!r})
sys.exit({exit_code})
""")
        script.chmod(0o755)
        return str(script)

    make.calls = lambda: [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    return make


OK = {"is_error": False, "result": " hello ", "usage": {"output_tokens": 3}}


def test_uses_the_cli_login_instead_of_an_inherited_api_key(fake, monkeypatch):
    client = ClaudeCode(command=fake(OK))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "stale")
    monkeypatch.delenv("CLAUDE_CODE_USE_API_KEY", raising=False)
    client.run("hi")
    monkeypatch.setenv("CLAUDE_CODE_USE_API_KEY", "1")
    client.run("hi")
    assert [c["api_key"] for c in fake.calls()] == [None, "stale"]


def test_stateless_call_is_isolated_and_has_no_tools(fake):
    reply = ClaudeCode(command=fake(OK), model="sonnet").run("prompt text", system="be brief")
    assert (reply.content, reply.usage) == ("hello", {"output_tokens": 3})
    call = fake.calls()[0]
    argv = call["argv"]
    assert call["stdin"] == "prompt text" and "prompt text" not in argv
    assert argv[argv.index("--tools") + 1] == "" and "--allowedTools" not in argv
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--system-prompt") + 1] == "be brief"
    assert argv[argv.index("--model") + 1] == "sonnet"


def test_session_is_created_once_then_resumed_from_the_same_directory(fake, tmp_path):
    client = ClaudeCode(command=fake(OK), session_dir=tmp_path / "s")
    client.run("one", session="chat-1")
    client.run("two", session="chat-1")
    modes = [next(a for a in c["argv"] if a in ("--resume", "--session-id")) for c in fake.calls()]
    assert modes == ["--resume", "--session-id", "--resume"]
    assert len({c["cwd"] for c in fake.calls()}) == 1
    # The CLI would otherwise replay the first turn's system prompt on every resume.
    assert all(c["argv"][c["argv"].index("--system-prompt-snapshot") + 1] == "off" for c in fake.calls())


def test_named_tools_are_available_and_preapproved(fake):
    ClaudeCode(command=fake(OK), tools=("Read", "Grep")).run("x")
    argv = fake.calls()[0]["argv"]
    assert argv[argv.index("--tools") + 1] == argv[argv.index("--allowedTools") + 1] == "Read,Grep"


@pytest.mark.parametrize("reply, code, message", [
    ({"is_error": True, "result": "Invalid API key"}, 1, "Invalid API key"),
    ({"is_error": False, "result": "  "}, 0, "claude failed"),
    ({"is_error": False}, 0, "empty reply"),
    ("not json", 1, "without JSON"),
])
def test_failures_raise_with_the_cli_message(fake, reply, code, message):
    with pytest.raises(ClaudeCodeError, match=message):
        ClaudeCode(command=fake(reply, code)).run("x")


def test_missing_executable_and_timeout_raise(fake):
    missing = ClaudeCode(command="/nonexistent/claude")
    assert not missing.available()
    with pytest.raises(ClaudeCodeError, match="cannot run"):
        missing.run("x")
    with pytest.raises(ClaudeCodeError, match="did not answer"):
        ClaudeCode(command=fake(OK, sleep=5), timeout=0.5).run("x")


def test_async_call(fake):
    assert asyncio.run(ClaudeCode(command=fake(OK)).run_async("x")).content == "hello"

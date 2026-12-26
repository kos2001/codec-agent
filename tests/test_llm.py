"""L0: how generation uses Claude Code — configuration, provenance, and what a run records.

A real executable stands in for `claude` (the `fake` fixture); no login or network is needed.
"""
import json
import shutil
import tempfile
from pathlib import Path

import pytest

from test_claude_code import fake  # noqa: F401 — fixture

import gate  # noqa: E402 — test_claude_code put pipeline/ on sys.path
import generate as gen  # noqa: E402
import generate_tb  # noqa: E402
import llm  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def reply(text, models=("claude-test-1",)):
    return {"is_error": False, "result": text,
            "usage": {"input_tokens": 5, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 100,
                      "output_tokens": 7},
            "modelUsage": {m: {"outputTokens": 7} for m in models}}


@pytest.fixture
def config(tmp_path, monkeypatch):
    """No CLAUDE_CODE_* from the developer's shell or .env; returns the .env path to write."""
    for name in ("COMMAND", "MODEL", "TIMEOUT"):
        monkeypatch.delenv(f"CLAUDE_CODE_{name}", raising=False)
    monkeypatch.setattr(llm, "ENV_FILE", tmp_path / ".env")
    return tmp_path / ".env"


@pytest.fixture
def archive(tmp_path, monkeypatch):
    """Runs go to a temporary archive; candidates to a throwaway directory inside the repo's build/."""
    monkeypatch.setattr(gate, "RUNS", tmp_path / "runs")
    (gate.ROOT / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=gate.ROOT / "build") as d:
        monkeypatch.setattr(gen, "BUILD", Path(d))
        monkeypatch.setattr(generate_tb, "BUILD", Path(d))
        yield tmp_path / "runs"


def test_configuration_defaults_then_dotenv_then_environment(config, monkeypatch):
    c = llm.client()
    assert (c.command, c.model, c.timeout, c.tools) == ("claude", "", 600.0, ())
    config.write_text("CLAUDE_CODE_MODEL=from-file\nCLAUDE_CODE_TIMEOUT=30\nHERMES_MODEL=codec-agent\n")
    monkeypatch.setenv("CLAUDE_CODE_MODEL", "from-env")
    c = llm.client()
    assert (c.model, c.timeout) == ("from-env", 30.0)


def test_health_reports_the_executable_and_does_not_vouch_for_the_login(config, fake, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CLAUDE_CODE_COMMAND", "/nonexistent/claude")
    h = llm.health()
    assert h["available"] is False and "/nonexistent/claude" in h["error"]
    monkeypatch.setenv("CLAUDE_CODE_COMMAND", fake(reply("x")))
    h = llm.health()
    assert h["available"] is True and h["login_checked"] is False and "error" not in h


def test_role_prompt_does_not_leak_the_committed_implementation():
    for module in gate.MODULES:
        body = (gate.BASELINE_RTL / f"{module}.sv").read_text().split(");", 1)[1]
        assert not [l.strip() for l in body.splitlines() if len(l.strip()) > 12
                    and not l.strip().startswith("//") and l.strip() in llm.SYSTEM]


def test_run_records_claude_code_and_the_models_that_answered(config, archive, fake, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CLAUDE_CODE_COMMAND", fake(reply("no code here", ("claude-b", "claude-a"))))
    monkeypatch.setenv("CLAUDE_CODE_MODEL", "sonnet")
    r = gen.run("g711_ulaw_enc", max_iters=2)
    assert r["outcome"] == "EXHAUSTED"
    assert (r["generator"], r["model"], r["requested_model"]) == ("claude-code", "claude-a + claude-b", "sonnet")
    a = r["attempts"][0]
    assert a["models"] == ["claude-a", "claude-b"]
    # The archive and the UI keep one token vocabulary; cached prompt tokens are prompt tokens.
    assert a["usage"] == {"prompt_tokens": 125, "completion_tokens": 7, "total_tokens": 132}
    assert "hermes" not in json.dumps(r).lower()
    assert json.loads((archive / f"{r['run_id']}-generate.json").read_text()) == r

    first, second = fake.calls()
    assert first["stdin"] == gen.build_prompt("g711_ulaw_enc")
    for call in (first, second):
        argv = call["argv"]
        assert argv[argv.index("--system-prompt") + 1] == llm.SYSTEM
        assert argv[argv.index("--tools") + 1] == "" and "--no-session-persistence" in argv


@pytest.mark.parametrize("run", [gen.run, generate_tb.run])
def test_cli_failure_is_errored_and_names_no_model(config, archive, fake, monkeypatch, run):  # noqa: F811
    monkeypatch.setenv("CLAUDE_CODE_COMMAND", fake({"is_error": True, "result": "Invalid API key"}, 1))
    monkeypatch.setenv("CLAUDE_CODE_MODEL", "sonnet")
    r = run("g711_ulaw_enc", max_iters=3)
    assert r["outcome"] == "ERRORED" and len(r["attempts"]) == 1
    assert "Invalid API key" in r["attempts"][0]["error"]
    assert r["model"] is None and r["requested_model"] == "sonnet"


@pytest.mark.skipif(not shutil.which("iverilog"), reason="iverilog absent: missing evidence")
def test_a_testbench_reply_is_judged_and_archived_as_claude_code(config, archive, fake, monkeypatch):  # noqa: F811
    tb = (FIX / "tb_g711_ulaw_enc_vacuous.sv").read_text()
    monkeypatch.setenv("CLAUDE_CODE_COMMAND", fake(reply(f"```systemverilog\n{tb}\n```")))
    r = generate_tb.run("g711_ulaw_enc", max_iters=1)
    assert r["outcome"] == "WEAK" and r["kill_pct"] == 0.0
    assert (r["generator"], r["model"]) == ("claude-code", "claude-test-1")


def test_api_health_and_history_stay_compatible(config, tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    import sys
    sys.path.insert(0, str(gate.ROOT))
    from api import server

    monkeypatch.setenv("CLAUDE_CODE_COMMAND", "/nonexistent/claude")
    h = server.health()
    assert h["claude_code"]["available"] is False
    assert set(h["hermes"]) >= {"base_url", "model", "key_configured", "model_available", "error"}
    assert h["hermes"]["model_available"] is False and h["hermes_model"] is None

    old = gate.RUNS / "20260917-232539-g711_alaw_enc-generate.json"
    runs = tmp_path / "runs"
    runs.mkdir()
    shutil.copy(old, runs)
    new = {**json.loads(old.read_text()), "run_id": "new", "generator": "claude-code", "model": "claude-test-1"}
    (runs / "20270101-000000-g711_alaw_enc-generate.json").write_text(json.dumps(new))
    monkeypatch.setattr(gate, "RUNS", runs)
    assert [(r["generator"], r["model"]) for r in server.generate_runs()] == [
        ("claude-code", "claude-test-1"), ("hermes", "deepseek/deepseek-v4.1-flash")]
    assert server.generate_run(old.name) == json.loads(old.read_text())

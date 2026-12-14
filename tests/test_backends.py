import io
import sys
from pathlib import Path

import pytest
from rich.console import Console

from offpilot import backends, cli, config
from offpilot.agent import NullUI
from offpilot.backends import AcpAgent, AgentCLI, ClaudeAgent
from offpilot.client import ModelError
from offpilot.permissions import Permissions
from offpilot.tools import Workspace

FAKE = str(Path(__file__).with_name("fake_agents.py"))


class UI(NullUI):
    def __init__(self, answers=("y",)):
        self.answers, self.events = list(answers), []

    def on_text(self, chunk):
        self.events.append(("text", chunk))
        if chunk == "working":
            raise KeyboardInterrupt  # Ctrl+C while the agent works

    def on_reasoning(self, chunk):
        self.events.append(("thought", chunk))

    def end_stream(self, text):
        self.events.append(("end", text))

    def on_tool_start(self, call, change):
        self.events.append(("tool", call.name, change.rel if change else None))

    def confirm(self, call, change):
        self.events.append(("ask", call.name))
        return self.answers.pop(0)

    def on_tool_result(self, call, result):
        self.events.append(("result", result))

    def stop(self):
        pass


def make(kind, tmp_path, ui, mode="ask", extra=()):
    (tmp_path / "calc.py").write_text("return a - b\n")
    spec = AgentCLI(kind, "Fake", "Nowhere", (sys.executable, FAKE, kind, *extra), kind, "run `fake login`")
    cls = AcpAgent if kind == "acp" else ClaudeAgent
    return cls(spec, config.Config(), Workspace(tmp_path), Permissions(mode), ui)


@pytest.fixture(params=["acp", "claude"])
def kind(request):
    return request.param


def test_streams_text_and_thought(kind, tmp_path):
    ui = UI()
    agent = make(kind, tmp_path, ui)
    try:
        assert agent.run("hello") == "Hello!"
        assert ("thought", "user greets") in ui.events and ui.events[-1] == ("end", "Hello!")
        assert agent.run("hello") == "Hello!"  # same process, second turn
    finally:
        agent.close()


@pytest.mark.parametrize("answer,expect", [("y", "a + b"), ("n", "a - b"), ("a", "a + b")])
def test_edit_goes_through_offpilot_approval(kind, tmp_path, answer, expect):
    ui = UI([answer])
    agent = make(kind, tmp_path, ui)
    try:
        final = agent.run("edit")
        assert expect in (tmp_path / "calc.py").read_text()
        tool = next(e for e in ui.events if e[0] == "tool")
        assert tool[2] == "calc.py"  # the diff is shown before the question
        assert ui.events.index(tool) < ui.events.index(next(e for e in ui.events if e[0] == "ask"))
        assert final.startswith("done")
    finally:
        agent.close()


def test_always_and_modes_skip_the_prompt(kind, tmp_path):
    ui = UI(["a"])
    agent = make(kind, tmp_path, ui)
    try:
        agent.run("edit")
        (tmp_path / "calc.py").write_text("return a - b\n")
        agent.run("edit")  # "always" for edits: not asked again
        assert sum(e[0] == "ask" for e in ui.events) == 1
        assert "a + b" in (tmp_path / "calc.py").read_text()
    finally:
        agent.close()
    ui = UI([])
    agent = make(kind, tmp_path, ui, mode="plan")
    try:
        agent.run("edit")
        assert "a - b" in (tmp_path / "calc.py").read_text() and not any(e[0] == "ask" for e in ui.events)
    finally:
        agent.close()


def test_declined_with_words_reaches_the_agent(kind, tmp_path):
    ui = UI(["n:use a test first"])
    agent = make(kind, tmp_path, ui)
    try:
        agent.run("edit")
        said = "".join(e[1] for e in ui.events if e[0] == "text") + str(ui.events)
        assert "use a test first" in said
    finally:
        agent.close()


def test_typed_ahead_keys_never_approve(kind, tmp_path):
    console = Console(file=io.StringIO(), width=100)
    ui = cli.RichUI(console, interactive=True)
    typed = ["y", "y"]
    console.input = lambda prompt="": typed.pop(0) if typed else (_ for _ in ()).throw(EOFError)
    ui.flush = typed.clear  # what tcflush does to keys typed before the prompt
    agent = make(kind, tmp_path, ui)
    try:
        agent.run("edit")
        assert "a - b" in (tmp_path / "calc.py").read_text()
        out = console.file.getvalue()
        assert "a + b" in out  # the diff was shown; the typed-ahead "y" was flushed, then EOF = no
    finally:
        agent.close()


def test_ctrl_c_cancels_the_turn_and_keeps_the_session(kind, tmp_path):
    ui = UI()
    agent = make(kind, tmp_path, ui)
    try:
        with pytest.raises(KeyboardInterrupt):
            agent.run("slow")
        child = agent.child
        assert child is not None and child.p.poll() is None  # cancelled cleanly, not killed
        assert agent.run("hello") == "Hello!"
        assert agent.child is child
    finally:
        agent.close()
    assert child.p.poll() is not None  # closed on exit


def test_not_signed_in_is_a_clear_message(tmp_path):
    agent = make("acp", tmp_path, UI(), extra=("--no-auth",))
    with pytest.raises(ModelError, match="fake login"):
        agent.run("hello")
    agent = make("claude", tmp_path, UI())
    try:
        with pytest.raises(ModelError, match="fake login"):
            agent.run("login")
    finally:
        agent.close()


def test_missing_cli(tmp_path):
    spec = AgentCLI("x", "X", "Y", ("offpilot-no-such-cli",), "acp", "")
    agent = AcpAgent(spec, config.Config(), Workspace(tmp_path), Permissions(), UI())
    with pytest.raises(ModelError, match="not installed"):
        agent.run("hi")


def test_detect_and_cli_flag(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(backends.shutil, "which", lambda name: "/bin/x" if name == "agy" else None)
    assert backends.detect() == ["agy"]
    with pytest.raises(SystemExit):
        cli.main(["--agent", "claude", "-p", "hi", "-C", str(tmp_path)])
    assert "`claude` was not found" in capsys.readouterr().err.replace("\n", " ")


def test_picker_lists_agents():
    console = Console(file=io.StringIO(), width=100)
    console.input = lambda prompt="": "3"
    assert cli.pick_model(["qwen3.5:9b", "llama3"], console, ["claude", "agy"]) == "agent:claude"
    assert "claude  ☁ Claude Code" in console.file.getvalue()


def test_header_shows_cloud_agent(tmp_path):
    console = Console(file=io.StringIO(), width=100)
    agent = make("acp", tmp_path, UI())
    agent.spec = backends.AGENT_CLIS["claude"]
    cli.header(console, agent)
    assert "☁ Claude Code" in console.file.getvalue()


def test_config_agent_key(monkeypatch):
    monkeypatch.setenv("OFFPILOT_AGENT", "agy")
    assert config.load().agent == "agy"
    monkeypatch.setenv("OFFPILOT_AGENT", "nope")
    with pytest.raises(SystemExit):
        config.load()

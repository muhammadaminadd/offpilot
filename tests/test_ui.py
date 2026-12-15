import io

from rich.console import Console

from offpilot.cli import RichUI
from offpilot.toolcall import ToolCall


def make_ui(answers):
    console = Console(file=io.StringIO(), width=100)
    it = iter(answers)
    console.input = lambda prompt="": next(it)
    return RichUI(console, interactive=True), console


def test_enter_alone_never_approves():
    ui, _ = make_ui(["", "", "n"])
    assert ui.confirm(ToolCall("run", {"command": "rm -rf build"}), None) == "n"


def test_answers():
    cases = [("y", "y"), ("Yes", "y"), ("a", "a"), ("no", "n"), ("use ruff instead", "n:use ruff instead")]
    for typed, expected in cases:
        ui, _ = make_ui([typed])
        assert ui.confirm(ToolCall("run", {"command": "x"}), None) == expected


def test_reasoning_line_shown_when_reply_is_only_a_tool_call():
    ui, console = make_ui([])
    ui.begin_stream()
    ui.on_reasoning("The user wants the bug fixed. I should read calc.py first.")
    ui.end_stream("")
    assert "I should read calc.py first." not in console.file.getvalue()  # only once a tool follows
    ui.on_tool_start(ToolCall("read_file", {"path": "calc.py"}), None)
    assert "I should read calc.py first." in console.file.getvalue()


def test_empty_reply_thought_is_not_shown_twice(fake_model, tmp_path):
    """Thinking model ends a step with reasoning only, then (nudged) restates it as the answer."""
    from offpilot import config
    from offpilot.agent import Agent
    from offpilot.permissions import Permissions
    from offpilot.tools import Workspace
    answer = "No README found; the echo command printed hello."
    fake_model.script({"reasoning": answer}, {"reasoning": "I already answered.", "text": answer})
    ui, console = make_ui([])
    agent = Agent(config.Config(base_url=fake_model.base_url, model="qwen2.5-coder:7b"), Workspace(tmp_path),
                  Permissions("ask"), ui)
    assert agent.run("check the readme") == answer
    assert console.file.getvalue().count("No README found") == 1


def test_user_message_block_keeps_lines_and_has_background():
    from offpilot.cli import show_user_message
    console = Console(file=io.StringIO(), width=40, force_terminal=True, color_system="truecolor")
    show_user_message(console, "fix calc.py\nand add tests")
    out = console.file.getvalue()
    assert "48;2;58;58;58m" in out  # #3a3a3a background
    plain = Console(file=io.StringIO(), width=40)
    show_user_message(plain, "fix calc.py\nand add tests")
    assert plain.file.getvalue().splitlines() == ["› fix calc.py", "  and add tests"]


def test_user_message_without_colour(monkeypatch):
    from offpilot.cli import show_user_message
    monkeypatch.setenv("NO_COLOR", "1")
    console = Console(file=io.StringIO(), width=40, force_terminal=True)
    show_user_message(console, "salom")
    assert "48;" not in console.file.getvalue() and "› salom" in console.file.getvalue()


class TypeAhead:
    """Fake terminal input: a buffer of typed lines that flush() empties, like tcflush."""

    def __init__(self, ui, console, typed):
        self.buffer = list(typed)
        console.input = self.read
        ui.flush = self.buffer.clear
        self.prompts = 0

    def read(self, prompt=""):
        self.prompts += 1
        if not self.buffer:
            raise EOFError  # nothing left: the user did not answer
        return self.buffer.pop(0)


def test_typed_ahead_keys_never_answer_a_prompt():
    ui, console = make_ui([])
    TypeAhead(ui, console, ["y", "", "", ""])  # "y\n\n\n" typed while the model was working
    answers = [ui.confirm(ToolCall("run", {"command": f"cmd{i}"}), None) for i in range(4)]
    assert answers == ["n", "n", "n", "n"]  # flushed before every prompt: nothing approved


def test_stray_newlines_then_explicit_yes_approves_only_once():
    ui, console = make_ui([])
    ta = TypeAhead(ui, console, [])
    ui.flush = lambda: None  # keys typed after the prompt appeared are real answers
    ta.buffer[:] = ["", "", "y", ""]
    assert ui.confirm(ToolCall("run", {"command": "a"}), None) == "y"
    assert ui.confirm(ToolCall("run", {"command": "b"}), None) == "n"  # only "" left, then EOF


def test_eof_never_approves():
    ui, console = make_ui([])
    TypeAhead(ui, console, [])
    assert ui.confirm(ToolCall("write_file", {"path": "x"}), None) == "n"


def _agent():
    from pathlib import Path
    from types import SimpleNamespace
    return SimpleNamespace(
        cfg=SimpleNamespace(model="qwen3.5:9b", base_url="http://localhost:11434/v1", tool_mode="auto"),
        ws=SimpleNamespace(root=Path("/private/tmp/claude-501/s/462569190629/scratchpad/try-project")),
        perms=SimpleNamespace(mode="ask"))


def test_header_fits_narrow_terminal():
    from pathlib import Path

    from offpilot.cli import header, short_path
    for width in (40, 60, 80):
        console = Console(file=io.StringIO(), width=width)
        header(console, _agent())
        out = console.file.getvalue()
        assert all(len(ln) <= width for ln in out.splitlines()), (width, out)
        assert "mode ask" in out and "try-project" in out
        assert ("██" in out) == (width >= 60)  # logo only when there is room beside the text
    import os
    assert short_path(Path("/a/bb/scratchpad/try-project"), 24) == os.sep.join(["…", "scratchpad", "try-project"])
    assert short_path(Path.home() / "x", 80) == "~" + os.sep + "x"


def test_output_survives_terminal_narrowing():
    """Printed at 120 columns, then re-wrapped by a narrower terminal: no borders, no blank wrapped rows."""
    import re
    from pathlib import Path

    from rich.cells import cell_len, chop_cells

    from offpilot.cli import Markdown, RichUI, TrimmedFile, header, render_diff, show_user_message
    from offpilot.tools import Change
    buf = io.StringIO()
    console = Console(file=TrimmedFile(buf), width=120, force_terminal=True, color_system="truecolor")
    header(console, _agent())
    show_user_message(console, "fix calc.py\nand add tests")
    RichUI(console, interactive=True).on_tool_start(ToolCall("run", {"command": "pytest -q tests/"}), None)
    console.print(render_diff(Change(Path("calc.py"), "calc.py", "a = 1\n", "a = 2\n")))
    console.print(Markdown("# Title\n\nSome answer text.\n\n---\n\n```python\nprint(1)\n```\n"))
    lines = re.sub(r"\x1b\[[0-9;]*m", "", buf.getvalue()).replace("\u00a0", " ").splitlines()
    assert not any(ch in "".join(lines) for ch in "│╭╮╰╯┃━")
    for narrow in (60, 40):
        for ln in lines:
            rows = chop_cells(ln, narrow) if cell_len(ln) > narrow else [ln]
            assert all(r.strip() for r in rows[1:]), (narrow, ln)


def test_start_screen_clears_only_when_asked():
    from offpilot.cli import start_screen
    for clear in (True, False):
        console = Console(file=io.StringIO(), width=80, force_terminal=True)
        start_screen(console, _agent(), clear)
        out = console.file.getvalue()
        assert ("\x1b[2J" in out) == clear and "\x1b[3J" not in out  # scrollback is never wiped here
        assert "offpilot" in out


def test_no_clear_env(monkeypatch):
    from offpilot import config
    monkeypatch.setenv("OFFPILOT_NO_CLEAR", "1")
    assert config.load().no_clear is True
    monkeypatch.setenv("OFFPILOT_NO_CLEAR", "0")
    assert config.load().no_clear is False



def test_copy_block_is_plain_text():
    import io

    from rich.console import Console

    from offpilot import cli
    console = Console(file=io.StringIO(), width=30, color_system=None)
    long = "A new model needs **lat**, long and radius values for every admin location"
    cli.render_answer(console, f"Here it is:\n<copy>\n{long}\n</copy>\nDone.")
    out = console.file.getvalue()
    assert "**lat**" in out  # markdown not rendered inside the block
    assert "<copy>" not in out and "Here it is:" in out and "Done." in out


def test_start_ollama_needs_the_binary(monkeypatch):
    import io

    from rich.console import Console

    from offpilot import cli
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    assert cli.start_ollama(Console(file=io.StringIO())) == []


def test_copy_card_is_not_copied_until_asked(monkeypatch):
    import io

    from rich.console import Console

    from offpilot import cli
    monkeypatch.setattr(cli, "copy_to_clipboard", lambda *a: (_ for _ in ()).throw(AssertionError))
    console = Console(file=io.StringIO(), width=40, color_system=None)
    last = cli.render_answer(console, "<copy>one</copy> and <copy>\ntwo\n</copy>", copy_key=True)
    assert last == "two" and console.file.getvalue().count("Ctrl+O") == 1


def test_quoted_answer_becomes_a_card():
    import io

    from rich.console import Console

    from offpilot import cli
    console = Console(file=io.StringIO(), width=60, color_system=None)
    assert cli.render_answer(console, '"Hello, how are you?"', copy_key=True) == "Hello, how are you?"
    assert cli.render_answer(console, 'He said "hi" to me.', copy_key=True) == ""

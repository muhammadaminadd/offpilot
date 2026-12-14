import io

from rich.console import Console

from kodchi.cli import RichUI
from kodchi.toolcall import ToolCall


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
    assert "I should read calc.py first." in console.file.getvalue()


def test_user_message_block_keeps_lines_and_has_background():
    from kodchi.cli import show_user_message
    console = Console(file=io.StringIO(), width=40, force_terminal=True, color_system="truecolor")
    show_user_message(console, "fix calc.py\nand add tests")
    out = console.file.getvalue()
    assert "48;2;58;58;58m" in out  # #3a3a3a background
    plain = Console(file=io.StringIO(), width=40)
    show_user_message(plain, "fix calc.py\nand add tests")
    assert plain.file.getvalue().splitlines() == ["› fix calc.py", "  and add tests"]


def test_user_message_without_colour(monkeypatch):
    from kodchi.cli import show_user_message
    monkeypatch.setenv("NO_COLOR", "1")
    console = Console(file=io.StringIO(), width=40, force_terminal=True)
    show_user_message(console, "salom")
    assert "48;" not in console.file.getvalue() and "› salom" in console.file.getvalue()

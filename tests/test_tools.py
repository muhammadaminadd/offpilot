import os
import subprocess
import sys

import pytest

from offpilot.tools import ToolError, Workspace, replace, truncate


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def main():\n    x = 1\n    return x\n")
    (tmp_path / "README.md").write_text("hello\nworld\n")
    return Workspace(tmp_path, shell_timeout=10, max_output=2000)


def test_read_file_numbered_and_windowed(ws):
    out = ws.run_tool("read_file", {"path": "src/app.py"})
    assert out.splitlines()[0] == "1| def main():"
    out = ws.run_tool("read_file", {"path": "src/app.py", "offset": 2, "limit": 1})
    assert "2|     x = 1" in out and "lines 2-2 of 3" in out


def test_read_errors(ws, tmp_path):
    (tmp_path / "bin.dat").write_bytes(b"\0\1\2")
    assert "binary" in ws.run_tool("read_file", {"path": "bin.dat"})
    assert "does not exist" in ws.run_tool("read_file", {"path": "nope.py"})
    assert "directory" in ws.run_tool("read_file", {"path": "src"})
    assert ws.run_tool("read_file", {"path": "src/app.py", "offset": "x"}).startswith("Error")


@pytest.mark.parametrize("path", ["../outside.txt", "/etc/passwd", "src/../../x"])
def test_paths_cannot_leave_project(ws, path):
    assert "outside the project" in ws.run_tool("read_file", {"path": path})
    assert "outside the project" in ws.run_tool("write_file", {"path": path, "content": "x"})


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need admin on Windows")
def test_symlink_escape_blocked(ws, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret").write_text("s")
    os.symlink(outside, ws.root / "link")
    assert "outside the project" in ws.run_tool("read_file", {"path": "link/secret"})


def test_write_creates_dirs_and_undo_removes(ws):
    assert ws.run_tool("write_file", {"path": "new/dir/f.txt", "content": "a\nb"}).startswith("created")
    assert (ws.root / "new/dir/f.txt").read_text() == "a\nb"
    assert ws.undo() == "removed new/dir/f.txt"
    assert not (ws.root / "new/dir/f.txt").exists()
    assert ws.undo() is None


def test_edit_and_undo_restores(ws):
    out = ws.run_tool("edit_file", {"path": "src/app.py", "old_text": "x = 1", "new_text": "x = 2"})
    assert out.startswith("updated")
    assert "x = 2" in (ws.root / "src/app.py").read_text()
    ws.undo()
    assert "x = 1" in (ws.root / "src/app.py").read_text()


def test_write_inside_git_dir_refused(ws):
    (ws.root / ".git").mkdir()
    assert "not allowed" in ws.run_tool("write_file", {"path": ".git/config", "content": ""})


def test_edit_requires_existing_file_and_args(ws):
    assert "does not exist" in ws.run_tool("edit_file", {"path": "x.py", "old_text": "a", "new_text": "b"})
    assert "required" in ws.run_tool("edit_file", {"path": "README.md", "old_text": "", "new_text": "b"})


def test_replace_exact_multiple_and_replace_all():
    assert replace("a b a", "b", "c") == "a c a"
    with pytest.raises(ToolError, match="2 times"):
        replace("a b a", "a", "c")
    assert replace("a b a", "a", "c", replace_all=True) == "c b c"


def test_replace_whitespace_tolerant_reindents():
    content = "class A:\n    def f(self):\n        return 1\n\nx = 2\n"
    # model lost the indentation
    out = replace(content, "def f(self):\n    return 1", "def f(self):\n    return 42")
    assert out == "class A:\n    def f(self):\n        return 42\n\nx = 2\n"


def test_replace_keeps_crlf():
    out = replace("a\r\n  b  \r\nc\r\n", "b", "B")  # exact match path
    assert out == "a\r\n  B  \r\nc\r\n"
    out = replace("x\r\n    y = 1\r\nz\r\n", "y = 1\nz", "y = 2\nz")
    assert out == "x\r\n    y = 2\r\nz\r\n"


def test_replace_not_found_gives_hint():
    with pytest.raises(ToolError, match="near line 2"):
        replace("one\ndef handler(event):\n    pass\n", "def handler(event):\n    return", "x")


def test_list_files_walk_and_pattern(ws):
    (ws.root / "node_modules").mkdir()
    (ws.root / "node_modules" / "junk.js").write_text("")
    out = ws.run_tool("list_files", {})
    assert "src/app.py" in out and "README.md" in out and "junk.js" not in out
    assert ws.run_tool("list_files", {"pattern": "*.py"}).strip() == "src/app.py"
    assert ws.run_tool("list_files", {"pattern": "*.rs"}) == "no files found"


def test_list_files_respects_gitignore(ws):
    if subprocess.run(["git", "--version"], capture_output=True).returncode != 0:
        pytest.skip("git missing")
    subprocess.run(["git", "init", "-q"], cwd=ws.root, check=True)
    (ws.root / ".gitignore").write_text("secret.txt\n")
    (ws.root / "secret.txt").write_text("x")
    out = ws.run_tool("list_files", {})
    assert "secret.txt" not in out and "src/app.py" in out
    assert "?? " in ws.run_tool("git", {"args": "status --short"})


def test_grep(ws):
    assert ws.run_tool("grep", {"pattern": r"x\s*="}) == "src/app.py:2: x = 1"
    assert ws.run_tool("grep", {"pattern": "hello", "glob": "*.py"}) == "no matches"
    (ws.root / "f.txt").write_text("call f(x\n")
    assert ws.run_tool("grep", {"pattern": "f(x"}) == "f.txt:1: call f(x"  # invalid regex -> literal


def test_run_command_and_exit_code(ws):
    out = ws.run_tool("run", {"command": "echo hi"})
    assert out.startswith("exit code 0") and "hi" in out
    assert ws.run_tool("run", {"command": "exit 3"}).startswith("exit code 3")


def test_run_timeout(ws):
    cmd = f'"{sys.executable}" -c "import time; time.sleep(30)"'
    out = ws.run_tool("run", {"command": cmd, "timeout": 1})
    assert "timed out after 1s" in out


def test_git_is_read_only(ws):
    assert "only these git subcommands" in ws.run_tool("git", {"args": "push origin main"})
    assert "only these git subcommands" in ws.run_tool("git", {"args": "git commit -m x"})


def test_unknown_tool(ws):
    assert ws.run_tool("rm_rf", {}).startswith("Error: unknown tool")


def test_truncate_keeps_head_and_tail():
    text = "A" * 100 + "B" * 100
    out = truncate(text, 50)
    assert out.startswith("A" * 30) and out.endswith("B" * 20) and "cut" in out
    assert truncate("short", 50) == "short"


def test_output_is_truncated(ws):
    (ws.root / "big.txt").write_text("\n".join(f"line {i}" for i in range(2000)))
    out = ws.run_tool("read_file", {"path": "big.txt", "limit": 2000})
    assert len(out) < 2200 and "characters cut" in out

"""The tools the model can call. Every path is confined to the project root."""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

READ_TOOLS = {"read_file", "list_files", "grep", "git"}
WRITE_TOOLS = {"write_file", "edit_file"}
SHELL_TOOLS = {"run"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".mypy_cache",
             ".pytest_cache", ".ruff_cache", "target", ".next", ".tox", ".idea", ".gradle"}
GIT_READONLY = {"status", "diff", "log", "show", "branch", "blame"}


def _p(desc: str, **props) -> dict:
    return {"type": "object", "properties": props, "required": desc.split()}


def _s(d: str) -> dict:
    return {"type": "string", "description": d}


def _i(d: str) -> dict:
    return {"type": "integer", "description": d}


# Kept short on purpose: every token here is paid on every request.
SPECS = [
    ("read_file", "Read a text file. Returns numbered lines.",
     _p("path", path=_s("file path"), offset=_i("first line, default 1"), limit=_i("max lines, default 300"))),
    ("write_file", "Create or overwrite a file with the full content.",
     _p("path content", path=_s("file path"), content=_s("complete new file content"))),
    ("edit_file", "Replace an exact snippet in a file. old_text must match once; include enough context.",
     _p("path old_text new_text", path=_s("file path"), old_text=_s("exact text to replace"),
        new_text=_s("replacement text"),
        replace_all={"type": "boolean", "description": "replace every match"})),
    ("list_files", "List project files (respects .gitignore). pattern is a glob like *.py.",
     _p("", path=_s("directory, default ."), pattern=_s("glob filter"))),
    ("grep", "Search file contents with a regex. Returns path:line: text.",
     _p("pattern", pattern=_s("regular expression"), path=_s("directory or file, default ."),
        glob=_s("only files matching this glob, e.g. *.ts"))),
    ("run", "Run a shell command in the project root. Returns exit code and output.",
     _p("command", command=_s("shell command"), timeout=_i("seconds"))),
    ("git", "Read-only git: status, diff, log, show, branch or blame, with arguments.",
     _p("args", args=_s('e.g. "status" or "diff --stat" or "log -n 5"'))),
]
TOOL_NAMES = {name for name, _, _ in SPECS}


def openai_tools() -> list[dict]:
    return [{"type": "function", "function": {"name": n, "description": d, "parameters": p}}
            for n, d, p in SPECS]


def text_protocol_doc() -> str:
    lines = []
    for name, desc, params in SPECS:
        args = ", ".join(
            f"{k}{'' if k in params['required'] else '?'}" for k in params["properties"])
        lines.append(f"- {name}({args}): {desc}")
    return "\n".join(lines)


class ToolError(Exception):
    pass


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = int(limit * 0.6)
    tail = limit - head
    cut = len(text) - head - tail
    return f"{text[:head]}\n... [{cut} characters cut] ...\n{text[-tail:]}"


@dataclass
class Change:
    path: Path
    rel: str
    old: str | None  # None = new file
    new: str


class Workspace:
    def __init__(self, root: Path, shell_timeout: int = 120, max_output: int = 8000):
        self.root = root.resolve()
        self.shell_timeout = shell_timeout
        self.max_output = max_output
        self.journal: list[tuple[Path, bytes | None]] = []

    # ---- paths -------------------------------------------------------------
    def resolve(self, path: str, must_exist: bool = False) -> Path:
        if not isinstance(path, str) or not path.strip():
            raise ToolError("path is required")
        p = Path(path.strip())
        full = (p if p.is_absolute() else self.root / p).resolve()
        if full != self.root and self.root not in full.parents:
            raise ToolError(f"{path} is outside the project folder ({self.root})")
        if must_exist and not full.exists():
            raise ToolError(f"{path} does not exist")
        return full

    def rel(self, full: Path) -> str:
        return full.relative_to(self.root).as_posix() or "."

    # ---- dispatch ----------------------------------------------------------
    def run_tool(self, name: str, args: dict) -> str:
        try:
            if name in WRITE_TOOLS:
                return self.apply(self.prepare(name, args))
            fn = getattr(self, "t_" + name, None)
            if name not in TOOL_NAMES or fn is None:
                raise ToolError(f"unknown tool {name!r}; available: {', '.join(sorted(TOOL_NAMES))}")
            return truncate(fn(**_clean(args)), self.max_output)
        except ToolError as e:
            return f"Error: {e}"
        except (TypeError, ValueError) as e:
            return f"Error: bad arguments for {name}: {e}"

    # ---- read tools --------------------------------------------------------
    def t_read_file(self, path: str, offset: int = 1, limit: int = 300) -> str:
        full = self.resolve(path, must_exist=True)
        if full.is_dir():
            raise ToolError(f"{path} is a directory; use list_files")
        data = full.read_bytes()
        if b"\0" in data[:8192]:
            raise ToolError(f"{path} looks binary ({len(data)} bytes)")
        lines = data.decode("utf-8", errors="replace").splitlines()
        offset, limit = max(1, int(offset or 1)), max(1, min(int(limit or 300), 2000))
        window = lines[offset - 1: offset - 1 + limit]
        width = len(str(offset + len(window)))
        body = "\n".join(f"{i:>{width}}| {ln[:500]}" for i, ln in enumerate(window, offset))
        if not lines:
            return f"{self.rel(full)} is empty"
        end = offset + len(window) - 1
        if offset > 1 or end < len(lines):
            body += f"\n(lines {offset}-{end} of {len(lines)}; use offset to read more)"
        return body

    def files(self, base: Path) -> list[Path]:
        """Project files under base, honouring .gitignore when git is available."""
        out = _git(self.root, ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
                               self.rel(base) if base != self.root else "."])
        if out is not None:
            return [self.root / f for f in sorted(set(out.split("\0"))) if f and (self.root / f).is_file()]
        found = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            found += [Path(dirpath) / f for f in sorted(filenames)]
        return found

    def t_list_files(self, path: str = ".", pattern: str = "") -> str:
        base = self.resolve(path or ".", must_exist=True)
        if base.is_file():
            return self.rel(base)
        rels = [self.rel(f) for f in self.files(base)]
        if pattern:
            rels = [r for r in rels if fnmatch.fnmatch(r, pattern) or fnmatch.fnmatch(r.rsplit("/", 1)[-1], pattern)]
        if not rels:
            return "no files found"
        extra = len(rels) - 300
        return "\n".join(rels[:300]) + (f"\n... and {extra} more (narrow with path or pattern)" if extra > 0 else "")

    def t_grep(self, pattern: str, path: str = ".", glob: str = "") -> str:
        try:
            rx = re.compile(pattern)
        except re.error:
            rx = re.compile(re.escape(pattern))
        base = self.resolve(path or ".", must_exist=True)
        targets = [base] if base.is_file() else self.files(base)
        hits: list[str] = []
        for f in targets:
            rel = self.rel(f)
            if glob and not (fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(f.name, glob)):
                continue
            try:
                if f.stat().st_size > 1_000_000:
                    continue
                data = f.read_bytes()
            except OSError:
                continue
            if b"\0" in data[:8192]:
                continue
            for n, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{rel}:{n}: {line.strip()[:200]}")
                    if len(hits) >= 100:
                        return "\n".join(hits) + "\n... (100 matches shown; narrow the search)"
        return "\n".join(hits) or "no matches"

    def t_git(self, args: str = "status") -> str:
        try:
            argv = shlex.split(args or "status")
        except ValueError as e:
            raise ToolError(str(e)) from None
        if argv and argv[0] == "git":
            argv = argv[1:]
        if not argv or argv[0] not in GIT_READONLY:
            raise ToolError(f"only these git subcommands are allowed: {', '.join(sorted(GIT_READONLY))}")
        if argv[0] == "log" and not any(a.startswith("-n") or a.startswith("--max-count") for a in argv):
            argv[1:1] = ["-n", "20", "--oneline"]
        out = _git(self.root, ["--no-pager", *argv], check_error=True)
        return out or "(no output)"

    # ---- shell -------------------------------------------------------------
    def t_run(self, command: str, timeout: int | None = None) -> str:
        if not command or not command.strip():
            raise ToolError("command is required")
        timeout = max(1, min(int(timeout or self.shell_timeout), 3600))
        kw: dict = {"start_new_session": True} if sys.platform != "win32" else {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        proc = subprocess.Popen(command, shell=True, cwd=self.root, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw)
        try:
            out, _ = proc.communicate(timeout=timeout)
            status = f"exit code {proc.returncode}"
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            out, _ = proc.communicate()
            status = f"timed out after {timeout}s (killed)"
        text = out.decode("utf-8", errors="replace").strip()
        return f"{status}\n{text}" if text else status

    # ---- write tools: prepare (for the diff) then apply ---------------------
    def prepare(self, name: str, args: dict) -> Change:
        args = _clean(args)
        full = self.resolve(args.get("path", ""))
        rel = self.rel(full)
        if ".git" in full.relative_to(self.root).parts:
            raise ToolError("writing inside .git is not allowed")
        if full.is_dir():
            raise ToolError(f"{rel} is a directory")
        old = full.read_text(encoding="utf-8", errors="replace") if full.exists() else None
        if name == "write_file":
            content = args.get("content")
            if not isinstance(content, str):
                raise ToolError("content (string) is required")
            return Change(full, rel, old, content)
        if old is None:
            raise ToolError(f"{rel} does not exist; use write_file to create it")
        old_text, new_text = args.get("old_text"), args.get("new_text")
        if not isinstance(old_text, str) or not isinstance(new_text, str) or not old_text:
            raise ToolError("old_text and new_text (strings) are required")
        return Change(full, rel, old, replace(old, old_text, new_text, bool(args.get("replace_all"))))

    def apply(self, change: Change) -> str:
        self.journal.append((change.path, change.path.read_bytes() if change.old is not None else None))
        change.path.parent.mkdir(parents=True, exist_ok=True)
        with open(change.path, "w", encoding="utf-8", newline="") as f:
            f.write(change.new)
        verb = "created" if change.old is None else "updated"
        return f"{verb} {change.rel} ({len(change.new.splitlines())} lines)"

    def undo(self) -> str | None:
        if not self.journal:
            return None
        path, data = self.journal.pop()
        if data is None:
            path.unlink(missing_ok=True)
            return f"removed {self.rel(path)}"
        path.write_bytes(data)
        return f"restored {self.rel(path)}"


def replace(content: str, old: str, new: str, replace_all: bool = False) -> str:
    count = content.count(old)
    if count == 1 or (count > 1 and replace_all):
        return content.replace(old, new)
    if count > 1:
        raise ToolError(f"old_text matches {count} times; add surrounding lines to make it unique "
                        "or set replace_all")
    # Fallback for small models: match line by line ignoring indentation and trailing spaces.
    lines = content.splitlines(keepends=True)
    want = [ln.strip() for ln in old.strip("\n").splitlines()]
    starts = [i for i in range(len(lines) - len(want) + 1)
              if [ln.strip() for ln in lines[i:i + len(want)]] == want]
    if len(starts) != 1:
        hint = _closest(lines, want[0] if want else "")
        raise ToolError("old_text not found" + (" (it matches several places ignoring whitespace)"
                                                if starts else "") + hint)
    i = starts[0]
    got_indent = _indent(lines[i])
    old_indent = _indent(old.strip("\n").splitlines()[0])
    new_lines = []
    for k, ln in enumerate(new.splitlines()):
        if k < len(want) and ln.strip() == want[k] and ln.strip():
            ln = _indent(lines[i + k]) + ln.strip()  # unchanged line: keep the file's own indent
        elif ln.startswith(old_indent):
            ln = got_indent + ln[len(old_indent):]
        new_lines.append(ln)
    eol = "\r\n" if lines[i].endswith("\r\n") else "\n"
    tail_eol = lines[i + len(want) - 1].endswith(("\n", "\r"))
    block = eol.join(new_lines) + (eol if tail_eol and new_lines else "")
    return "".join(lines[:i]) + block + "".join(lines[i + len(want):])


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _closest(lines: list[str], first: str) -> str:
    first = first.strip()
    if not first:
        return ""
    for n, ln in enumerate(lines, 1):
        if first[:40] and first[:40] in ln:
            return f"; the first line appears near line {n}: {ln.strip()[:120]!r}. read_file it and retry"
    return "; read_file the file and copy the exact text"


def _clean(args: dict) -> dict:
    return {k: v for k, v in (args or {}).items() if v is not None}


def _git(root: Path, argv: list[str], check_error: bool = False) -> str | None:
    try:
        r = subprocess.run(["git", *argv], cwd=root, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        if check_error:
            raise ToolError("git is not available") from None
        return None
    if r.returncode != 0:
        if check_error:
            raise ToolError(r.stderr.decode(errors="replace").strip() or "git failed")
        return None
    return r.stdout.decode("utf-8", errors="replace").rstrip()


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        proc.kill()

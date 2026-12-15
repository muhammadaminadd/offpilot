"""Command line entry point: connection setup, interactive REPL, one-shot mode, rendering."""

from __future__ import annotations

import argparse
import base64
import difflib
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from rich.cells import cell_len
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Heading, HorizontalRule
from rich.markdown import Markdown as RichMarkdown
from rich.spinner import Spinner
from rich.syntax import Syntax
from rich.text import Text

from . import __version__, backends, client, config
from .agent import Agent, load_instructions
from .permissions import MODES, Permissions
from .toolcall import ToolCall
from .tools import Change, Workspace

HELP = """\
**Slash commands**

| command | what it does |
|---|---|
| `/help` | this help |
| `/model [name]` | list local models and agent CLIs, or switch (saved as default) |
| `/agent [name\\|local]` | drive an installed agent CLI (claude, agy, gemini, codex) or go back to local |
| `/mode [ask\\|auto-edit\\|plan\\|yolo]` | permission mode (Shift+Tab cycles) |
| `/undo` | revert the last file change offpilot made |
| `/diff` | `git diff` of the working tree |
| `/compact` | summarise the conversation to free context |
| `/clear` | start a fresh conversation and clear the screen |
| `/tokens` | context window usage |
| `/init` | ask the model to write an `AGENTS.md` for this project |
| `/exit` | quit (also Ctrl+D) |

Ctrl+O copies the last copy card (translations, messages, commands) to the clipboard.

Enter sends · Esc then Enter inserts a newline · Ctrl+C interrupts the model.
offpilot clears the screen on start; `--no-clear` (or `OFFPILOT_NO_CLEAR=1`) keeps it.
"""

NO_SERVER = """\
[bold red]No local model server found.[/]

offpilot looked for Ollama (:11434), LM Studio (:1234), llama.cpp (:8080) and vLLM (:8000).

[bold]Quick start with Ollama[/]
  1. Install it: https://ollama.com/download   (macOS: [cyan]brew install ollama[/])
  2. Start it:   [cyan]ollama serve[/]   (the desktop app starts it for you)
  3. Get a coding model, e.g. [cyan]ollama pull qwen2.5-coder:7b[/]  (~4.7 GB)
  4. Run [cyan]offpilot[/] again.

[bold]Other servers[/]
  LM Studio: Developer tab → Start server.  llama.cpp: [cyan]llama-server -m model.gguf --jinja[/]
  Any OpenAI-compatible URL: [cyan]offpilot --base-url http://host:port/v1[/] or set OFFPILOT_BASE_URL.
"""

INIT_PROMPT = (
    "Explore this project (list_files, read the README and the build/config files) and write a concise "
    "AGENTS.md at the project root for coding agents: what the project is, how to build, run and test "
    "it, code layout, and conventions. Under 60 lines. Do not change any other file."
)


def flush_typed_ahead() -> None:
    """Drop keys typed before an approval prompt appeared, so they can never answer it."""
    try:
        if sys.platform == "win32":
            import msvcrt

            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios

            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except (OSError, ValueError, ImportError):
        pass  # not a real terminal (tests, pipes): nothing to flush


class RichUI:
    """Renders the agent's activity in the terminal."""

    flush = staticmethod(flush_typed_ahead)

    def __init__(self, console: Console, interactive: bool, auto_yes: bool = False, oneshot: bool = False):
        self.console = console
        self.interactive = interactive
        self.auto_yes = auto_yes
        self.oneshot = oneshot
        self.live: Live | None = None
        self.buffer = ""
        self.reasoning = ""
        self.pending = ""  # oneshot: text shown only if more work follows
        self.thought = ""  # last reasoning of a reply with no words, shown only if a tool call follows
        self.last_copy = ""  # the last <copy> card, copied on COPY_KEY

    # -- streaming --
    def _render(self):
        if not self.buffer.strip():
            spinner = Spinner("dots", Text("thinking…", style="dim"))
            if not self.reasoning.strip():
                return spinner
            tail = "\n".join(self.reasoning.rstrip().splitlines()[-6:])
            return Group(spinner, Text(tail, style="dim italic"))
        tail = "\n".join(self.buffer.rstrip().splitlines()[-12:])
        return Group(Spinner("dots", Text("writing…", style="dim")), Text(tail, style="dim"))

    def begin_stream(self):
        self.buffer, self.reasoning, self.thought = "", "", ""
        if self.console.is_terminal:
            self.live = Live(get_renderable=self._render, console=self.console, transient=True,
                             refresh_per_second=10)
            self.live.start()

    def on_text(self, chunk):
        self.buffer += chunk

    def on_reasoning(self, chunk):
        self.reasoning += chunk

    def stop(self):
        if self.live:
            self.live.stop()
            self.live = None

    def end_stream(self, text):
        self.stop()
        if not text:
            # No words. If a tool call follows, its thought explains why (see _show_thought). If none
            # follows, the reply was empty and the model is asked again: its answer usually restates
            # this thought, so printing it here would show the same text twice.
            self.thought = "" if self.oneshot else " ".join(self.reasoning.split())
            return
        if self.oneshot:
            self.pending = text
        else:
            self.last_copy = render_answer(self.console, text, copy_key=self.interactive) or self.last_copy

    def _show_thought(self):
        if self.thought:
            t = self.thought
            self.console.print(Text("💭 " + (t if len(t) <= 160 else "…" + t[-159:]), style="dim italic"))
            self.thought = ""

    # -- tools --
    def on_tool_start(self, call: ToolCall, change: Change | None):
        self._show_thought()
        if self.pending:
            render_answer(self.console, self.pending, style="dim")
            self.pending = ""
        self.console.print(Text.assemble(("● ", "cyan"), (call.name, "bold"), (f"({_summary(call)})", "dim")))
        if change is not None:
            self.console.print(render_diff(change))
        elif call.name == "run":
            cmd = str(call.args.get("command", ""))
            code = Syntax(cmd, "bash", background_color="default").highlight(cmd)
            code.rstrip()
            self.console.print(Text("$ ", style="bold yellow") + code)

    def confirm(self, call: ToolCall, change: Change | None) -> str:
        if self.auto_yes:
            return "y"
        if not self.interactive:
            what = "file changes" if change is not None else "shell commands"
            return (f"n:{what} are not allowed in this non-interactive run (the user can allow them with "
                    "offpilot --yes or allow_commands). Do not retry or change the command; finish the "
                    "task without it and say what the user should run.")
        what = "Apply this change" if change is not None else "Run this command"
        always = "all edits" if change is not None else "this command"
        question = (f"[bold black on yellow] {what}? [/] [bold green]\\[y]es[/] / [bold red]\\[n]o[/] / "
                    f"[bold cyan]\\[a]lways[/] [dim]({always}, this session) · or type what to do instead[/] › ")
        while True:
            self.flush()
            try:
                answer = self.console.input(question).strip()
            except EOFError:
                return "n"
            if answer:  # Enter alone does nothing: an approval must be explicit
                break
        low = answer.lower()
        if low in ("y", "yes", "ha", "h"):
            return "y"
        if low in ("a", "always", "doim"):
            return "a"
        if low in ("n", "no", "yo'q", "yoq"):
            return "n"
        return "n:" + answer

    def on_tool_result(self, call: ToolCall, result: str):
        lines = result.strip().splitlines() or [""]
        if call.name == "read_file" and not result.startswith("Error"):
            shown = [f"read {len(lines)} lines"]
        else:
            shown = lines[:4] + ([f"… (+{len(lines) - 4} lines)"] if len(lines) > 4 else [])
        style = "red" if result.startswith("Error") or "declined" in result[:40] else "dim"
        for i, ln in enumerate(shown):
            self.console.print(Text(("  ⎿ " if i == 0 else "    ") + ln[:200], style=style))

    def notice(self, message):
        self.stop()
        self._show_thought()  # e.g. "empty reply twice": the thought is all the user gets
        self.console.print(f"[yellow]› {message}[/]")


def _summary(call: ToolCall) -> str:
    a = call.args
    for key in ("path", "command", "pattern", "args"):
        if key in a:
            v = str(a[key]).replace("\n", " ")
            return v if len(v) < 80 else v[:77] + "…"
    return ""


def render_diff(change: Change, max_lines: int = 120):
    old = (change.old or "").splitlines(keepends=True)
    new = change.new.splitlines(keepends=True)
    label = "new file" if change.old is None else "a/" + change.rel
    lines = list(difflib.unified_diff(old, new, label, "b/" + change.rel, n=2))
    text = "".join(ln if ln.endswith("\n") else ln + "\n" for ln in lines)
    if len(lines) > max_lines:
        text = "".join(lines[:max_lines]) + f"\n... {len(lines) - max_lines} more diff lines\n"
    return Syntax(text.rstrip("\n") or "(no textual change)", "diff", word_wrap=True)


# ---------------------------------------------------------------- connection

def start_ollama(console: Console) -> list:
    """Ollama is installed but not running: start `ollama serve` in the background (it keeps running
    after offpilot exits, as with the Ollama app) and wait for it."""
    if not shutil.which("ollama"):
        return []
    log = config.config_dir() / "ollama.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    # Settings that suit a coding agent; the user's own environment wins.
    env = {"OLLAMA_CONTEXT_LENGTH": "32768", "OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0",
           **os.environ}
    detach = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
    with console.status("[dim]starting Ollama…[/]"):
        with open(log, "ab") as out:
            subprocess.Popen(["ollama", "serve"], stdout=out, stderr=out, stdin=subprocess.DEVNULL, env=env,
                             **detach)
        for _ in range(40):
            time.sleep(0.25)
            if found := client.discover():
                console.print(f"[dim]started Ollama (log: {log})[/]")
                return found
    return []


def connect(cfg: config.Config, console: Console, interactive: bool) -> list[str]:
    """Fill cfg.base_url and cfg.model. Returns the server's model list."""
    if cfg.base_url:
        cfg.base_url = client.normalize_url(cfg.base_url)
        try:
            models = client.list_models(cfg.base_url, cfg.api_key)
        except client.ModelError as e:
            console.print(f"[red]{e}[/]\nIs the server running? Check base_url / OFFPILOT_BASE_URL.")
            raise SystemExit(1) from None
    else:
        found = client.discover() or start_ollama(console)
        if not found:
            console.print(NO_SERVER)
            raise SystemExit(1)
        with_models = [f for f in found if f[2]] or found
        name, cfg.base_url, models = with_models[0]
        if len(found) > 1:
            console.print(f"[dim]found {', '.join(f[0] for f in found)}; using {name}[/]")
    chat_models = [m for m in models if "embed" not in m.lower()] or models
    if not chat_models:
        console.print(f"[red]The server at {cfg.base_url} has no models.[/]\n"
                      "With Ollama: [cyan]ollama pull qwen2.5-coder:7b[/] (or any coding model).")
        raise SystemExit(1)
    if cfg.model and cfg.model not in models:
        console.print(f"[yellow]model {cfg.model!r} is not on {cfg.base_url}; available: "
                      f"{', '.join(chat_models)}[/]")
        cfg.model = ""
    if not cfg.model:
        cfg.model = pick_model(chat_models, console) if interactive and len(chat_models) > 1 \
            else _default_model(chat_models)
    return chat_models


def _default_model(models: list[str]) -> str:
    return next((m for m in models if "coder" in m.lower()), models[0])


def pick_model(models: list[str], console: Console, agents: list[str] = (), current: str | None = None) -> str:
    """Pick a local model, or (when agents are given) an agent CLI, returned as 'agent:<key>'.

    In a terminal: arrow keys + Enter (Esc/Ctrl+C keeps `current`). Otherwise a numbered list."""
    default = _default_model(models) if models else f"agent:{agents[0]}"
    models = [*models, *(f"agent:{k}" for k in agents)]
    current = current if current in models else default

    def label(m: str) -> Text:
        # Text, not markup: model names are server data, and auto-highlight would colour the "5" in "3.5".
        name = Text.assemble(m[6:], (f"  ☁ {backends.AGENT_CLIS[m[6:]].label}", "dim")) if m.startswith(
            "agent:") else Text(m)
        return Text.assemble(name, ("  (default)", "dim") if m == default else "")

    if console.is_terminal:
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.shortcuts import choice

        def ansi(t: Text) -> ANSI:
            with console.capture() as cap:
                console.print(t, end="")
            return ANSI(cap.get())
        try:
            return choice("Pick a model (↑/↓, Enter):", options=[(m, ansi(label(m))) for m in models],
                          default=current)
        except (KeyboardInterrupt, EOFError):
            return current
    for i, m in enumerate(models, 1):
        console.print(Text.assemble((f"  {i:>2} ", "cyan"), label(m)))
    while True:
        try:
            raw = console.input("Pick a model number (Enter = default): ").strip()
        except EOFError:
            return default
        if not raw:
            return default
        if raw.isdigit() and 1 <= int(raw) <= len(models):
            return models[int(raw) - 1]
        if raw in models:
            return raw


# ------------------------------------------------- reflow-safe output
# The terminal may be narrowed after something is printed (a resized panel); it then re-wraps old
# lines. So nothing is padded or bordered out to the terminal width: such lines shatter on re-wrap.

class _LeftHeading(Heading):
    LEVEL_ALIGN = {}  # rich centres h1 with leading spaces


class _ShortRule(HorizontalRule):
    def __rich_console__(self, console, options):
        yield Text("─" * min(40, options.max_width), style="markdown.hr")


class Markdown(RichMarkdown):
    elements = {**RichMarkdown.elements, "heading_open": _LeftHeading, "hr": _ShortRule}


COPY_TAG = re.compile(r"<copy>\n?(.*?)\n?</copy>", re.S)
QUOTED = re.compile(r"\*{0,2}[\"“](.+)[\"”]\*{0,2}", re.S)


def copy_to_clipboard(text: str, console: Console) -> None:
    """Copy via the OS clipboard tool; fall back to OSC 52 (works over SSH in most terminals)."""
    tools = [["pbcopy"], ["clip"], ["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-b", "-i"]]
    for cmd in tools:
        if shutil.which(cmd[0]):
            data = text.encode("utf-16le" if cmd[0] == "clip" else "utf-8")
            if subprocess.run(cmd, input=data, capture_output=True).returncode == 0:
                return
    console.file.write(f"\x1b]52;c;{base64.b64encode(text.encode()).decode()}\a")
    console.file.flush()


CARD_BG = "on #1e2129"
CARD_STYLE = "#e6e6e6 " + CARD_BG


COPY_KEY = ("c-o", "Ctrl+O")


def copy_card(console: Console, text: str, copy_key: bool) -> None:
    """A filled card as wide as its text (not the terminal: reflow-safe), with the copy key in the
    top-right corner, like the copy button of a code block in a chat app."""
    badge = Text.assemble(("⧉ copy ", "#9aa4b2"), (COPY_KEY[1], "bold #c3cad5")) if copy_key else Text("")
    if console.no_color or console.color_system is None:
        console.print(Text.assemble(("── ", "dim"), badge, (" ──", "dim")))
        console.print(Text(text), highlight=False)
        console.print(Text("─" * 20, style="dim"))
        return
    inner = max(10, min(console.width - 4, 100))
    lines = [ln for para in text.split("\n") for ln in (Text(para).wrap(console, inner) or [Text("")])]
    width = max(max(ln.cell_len for ln in lines), badge.cell_len)
    pad = "\u00a0"  # NBSP: not trimmed, so the background stays
    top = Text(pad * (width + 2 - badge.cell_len), style=CARD_STYLE).append_text(badge).append(pad, CARD_STYLE)
    top.stylize(CARD_BG)
    rows = [top]
    for ln in lines:
        rows.append(Text(pad + ln.plain + pad * (width - ln.cell_len + 1) + pad, style=CARD_STYLE))
    rows.append(Text(pad * (width + 3), style=CARD_STYLE))
    console.print()
    for r in rows:
        console.print(r, highlight=False, soft_wrap=True)
    console.print()


def render_answer(console: Console, text: str, style: str = "", copy_key: bool = False) -> str:
    """Markdown, except <copy> blocks, shown as cards. Returns the last block's text: the REPL copies
    it when the user presses COPY_KEY (a terminal has no clickable buttons)."""
    if "<copy>" not in text and (q := QUOTED.fullmatch(text.strip())):
        text = f"<copy>{q[1]}</copy>"  # small models often answer a translation as one quoted line
    pos, last = 0, ""
    blocks = list(COPY_TAG.finditer(text))
    for m in blocks:
        if text[pos:m.start()].strip():
            console.print(Markdown(text[pos:m.start()].strip()), style=style)
        last = m[1]
        # shortcut: only the last card is copyable by key; add per-card keys if answers often hold several.
        copy_card(console, m[1], copy_key and m is blocks[-1])
        pos = m.end()
    if text[pos:].strip() or pos == 0:
        console.print(Markdown(text[pos:].strip()), style=style)
    return last


_TRAILING = re.compile(r"(?:[ ]|\x1b\[[0-9;]*m)+(?=\r?\n)")


class TrimmedFile:
    """Stdout wrapper that drops the spaces rich pads each line with (styles are kept)."""

    def __init__(self, file):
        self._file = file

    def write(self, text: str) -> int:
        return self._file.write(_TRAILING.sub(lambda m: "".join(re.findall(r"\x1b\[[0-9;]*m", m[0])), text))

    def __getattr__(self, name):
        return getattr(self._file, name)


# ---------------------------------------------------------------- REPL

# Light text on mid-dark grey: ~9:1 contrast, readable on both dark and light terminal themes.
USER_STYLE = "#eeeeee on #3a3a3a"


def short_path(path: Path, width: int) -> str:
    """`~` for home, then drop leading folders (…/a/b) until it fits in width."""
    s, home, sep = str(path), str(Path.home()), os.sep
    if s == home or s.startswith(home + sep):
        s = "~" + s[len(home):]
    if len(s) <= width:
        return s
    parts = s.split(sep)
    for i in range(1, len(parts)):
        tail = "…" + sep + sep.join(parts[i:])
        if len(tail) <= width:
            return tail
    return "…" + s[-(width - 1):]


# Pixel paper plane ("pilot"), one "██" per pixel so pixels come out square.
LOGO = [
    ".......#",
    ".....##.",
    "...####.",
    "#######.",
    "...##.#.",
    "....#...",
]
LOGO_FROM, LOGO_TO = (0x2D, 0xD4, 0xBF), (0x81, 0x8C, 0xF8)  # teal -> indigo, left to right
LOGO_COLS = len(LOGO[0]) * 2 + 3  # logo cells + gap before the text


def _logo_row(row: str) -> Text:
    t, n = Text(), len(row) - 1
    for x, px in enumerate(row):
        if px == "#":
            r, g, b = (round(a + (z - a) * x / n) for a, z in zip(LOGO_FROM, LOGO_TO, strict=True))
            t.append("██", f"#{r:02x}{g:02x}{b:02x}")
        else:
            t.append("  ")
    return t


def header(console: Console, agent: Agent) -> None:
    """Logo + plain lines, no box and no padding to the terminal width, so a later narrowing re-wraps cleanly."""
    cfg, root = agent.cfg, agent.ws.root
    instr = load_instructions(root).split(":", 1)[0].replace("Project instructions from ", "")
    url = cfg.base_url.removeprefix("http://")
    spec = getattr(agent, "spec", None)
    logo = console.width >= LOGO_COLS + 36  # too narrow: text only
    width = max(10, console.width - LOGO_COLS * logo)
    lines = [
        Text(f"offpilot {__version__}", "bold #818cf8"),
        Text.assemble((f"☁ {spec.label}", "bold yellow"), (f" · {spec.provider}, via `{spec.argv[0]}`", "dim"))
        if spec else Text.assemble((cfg.model, "cyan"), (f" · {url}", "dim")),
        Text(short_path(root, width), "dim"),
        Text(" · ".join([instr + " loaded"] * bool(instr) + [
            f"mode {agent.perms.mode}", *[f"tools {cfg.tool_mode}"] * (not spec), "/help"]), "dim"),
    ]
    if logo:
        top = (len(LOGO) - len(lines)) // 2
        rows = []
        for y, row in enumerate(LOGO):
            line = _logo_row(row)
            if 0 <= y - top < len(lines):
                line.append("   ").append_text(lines[y - top])
            line.rstrip()
            rows.append(line)
        lines = rows
    console.print()
    for line in lines:
        console.print(line, highlight=False, overflow="fold")
    console.print("─" * min(48, console.width), style="dim")


def start_screen(console: Console, agent: Agent, clear: bool) -> None:
    """Interactive start: header at the top of a cleared screen (scrollback kept, unlike /clear)."""
    if clear and console.is_terminal:
        console.clear()
    header(console, agent)


def clear_screen(console: Console) -> None:
    console.clear()
    if console.is_terminal:
        console.file.write("\x1b[3J")  # scrollback too (xterm, iTerm2, VS Code, most terminals)
        console.file.flush()


def show_user_message(console: Console, text: str) -> None:
    """Echo what the user typed as its own block, so it stands apart from the model's output."""
    lines = [("› " if i == 0 else "  ") + ln for i, ln in enumerate(text.splitlines() or [""])]
    if console.no_color or console.color_system is None:
        console.print(Text("\n".join(lines), style="bold"))
        return
    # Background only as wide as the text (not the terminal), padded with NBSP so trimming keeps it.
    width = max(cell_len(ln) for ln in lines) + 1
    console.print(Text("\n".join("\u00a0" + ln + "\u00a0" * (width - cell_len(ln)) for ln in lines),
                       style=USER_STYLE))

def repl(agent: Agent, ui: RichUI, console: Console, models: list[str]) -> None:
    # Some embedded terminals never answer cursor-position requests; prompt_toolkit then prints a warning.
    os.environ.setdefault("PROMPT_TOOLKIT_NO_CPR", "1")
    from prompt_toolkit import PromptSession
    from prompt_toolkit.completion import WordCompleter
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.key_binding import KeyBindings

    commands = ["/help", "/model", "/agent", "/mode", "/undo", "/diff", "/compact", "/clear", "/tokens", "/init",
                "/exit"]
    kb = KeyBindings()

    @kb.add("enter")
    def _(event):
        event.current_buffer.validate_and_handle()

    @kb.add("escape", "enter")
    def _(event):
        event.current_buffer.insert_text("\n")

    @kb.add(COPY_KEY[0])
    def _(event):
        from prompt_toolkit.application import run_in_terminal
        text = ui.last_copy

        def show():
            if text:
                copy_to_clipboard(text, console)
            console.print(Text("✓ copied" if text else "nothing to copy yet", style="green" if text else "dim"))
        run_in_terminal(show)

    @kb.add("s-tab")
    def _(event):
        agent.perms.cycle()
        event.app.invalidate()

    # The mode sits in the prompt itself: prompt_toolkit hides bottom_toolbar when CPR is off (see above).
    mode_style = {"ask": "ansibrightblack", "auto-edit": "ansiyellow", "plan": "ansicyan", "yolo": "ansired bold"}

    def prompt_message():
        cloud = [("ansiyellow", f"☁ {agent.spec.key} ")] if getattr(agent, "backend", False) else []
        return [*cloud, (mode_style[agent.perms.mode], f"{agent.perms.mode} "), ("", "› ")]

    hist = config.config_dir() / "history"
    hist.parent.mkdir(parents=True, exist_ok=True)
    session = PromptSession(history=FileHistory(str(hist)), key_bindings=kb, multiline=True,
                            completer=WordCompleter(commands, sentence=True),
                            erase_when_done=True)  # the typed text is re-drawn by show_user_message
    while True:
        try:
            line = session.prompt(prompt_message).strip()
        except KeyboardInterrupt:
            continue
        except EOFError:
            return
        if not line:
            continue
        show_user_message(console, line)
        if line.startswith("/"):
            action = slash(line, agent, console, models)
            if action == "exit":
                return
            if action and action.startswith("agent:"):
                agent = switch_agent(agent, action[6:], ui, console, models)
                continue
            if action == "init":
                run_turn(agent, ui, console, INIT_PROMPT)
            continue
        run_turn(agent, ui, console, line)


def run_turn(agent: Agent, ui: RichUI, console: Console, text: str) -> str | None:
    try:
        return agent.run(text)
    except KeyboardInterrupt:
        ui.stop()
        console.print("[yellow]interrupted[/]")
    except client.ModelError as e:
        ui.stop()
        console.print(f"[red]model error:[/] {e}")
    return None


def slash(line: str, agent: Agent, console: Console, models: list[str]) -> str | None:
    cmd, _, arg = line.partition(" ")
    arg = arg.strip()
    backend = getattr(agent, "backend", False)
    if cmd in ("/exit", "/quit", "/q"):
        return "exit"
    if backend and cmd in ("/undo", "/compact", "/tokens"):
        console.print(f"[dim]{cmd} is for local models; {agent.spec.label} keeps its own history "
                      "(git restores files)[/]")
        return None
    if cmd == "/agent":
        found = backends.detect()
        if arg:
            return f"agent:{arg}"
        if not found:
            console.print("[dim]no agent CLI found on PATH (claude, agy, gemini, codex-acp)[/]")
            return None
        choice = pick_model(["local"], console, found, f"agent:{agent.spec.key}" if backend else "local")
        return "agent:" + (choice[6:] if choice.startswith("agent:") else "local")
    if cmd == "/help":
        console.print(Markdown(HELP))
    elif cmd == "/clear":
        agent.reset()
        clear_screen(console)
        header(console, agent)
        console.print("[dim]conversation cleared[/]")
    elif cmd == "/compact":
        if not agent.compact():
            console.print("[dim]nothing to compact yet[/]")
        else:
            console.print(f"[dim]context now ~{agent.tokens()} tokens[/]")
    elif cmd == "/undo":
        done = agent.ws.undo()
        console.print(f"[green]{done}[/]" if done else "[dim]nothing to undo[/]")
        if done:
            agent.messages.append({"role": "user", "content": f"(note: the user undid your last change: {done})"})
            agent.messages.append({"role": "assistant", "content": "Noted."})
    elif cmd == "/diff":
        console.print(Syntax(agent.ws.run_tool("git", {"args": "diff"}), "diff"))
    elif cmd == "/tokens":
        console.print(f"~{agent.tokens()} of {agent.context_tokens} tokens "
                      f"({len(agent.messages)} messages; compacts at 70%)")
    elif cmd == "/mode":
        if arg and arg not in MODES:
            console.print(f"[red]modes: {', '.join(MODES)}[/]")
        else:
            agent.perms.mode = arg or agent.perms.cycle()
            console.print(f"mode: [bold]{agent.perms.mode}[/]")
    elif cmd == "/model":
        try:
            if agent.cfg.base_url or not backend:
                models[:] = client.list_models(agent.cfg.base_url, agent.cfg.api_key) or models
        except client.ModelError as e:
            console.print(f"[red]{e}[/]")
        found = backends.detect()
        if arg in found:
            return f"agent:{arg}"
        current = f"agent:{agent.spec.key}" if backend else agent.cfg.model
        choice = arg if arg in models else pick_model(models, console, found, current) if not arg else None
        if choice and choice.startswith("agent:"):
            return choice
        if choice is None:
            console.print(f"[red]unknown model {arg!r}[/]")
        elif backend:
            agent.cfg.model = choice
            config.save_choice("model", choice)
            return "agent:local"
        else:
            agent.cfg.model = choice
            path = config.save_choice("model", choice)
            console.print(f"model: [bold]{choice}[/] [dim](saved to {path})[/]")
    elif cmd == "/init":
        return "init"
    else:
        console.print(f"[red]unknown command {cmd}[/] — /help lists them")
    return None


# ---------------------------------------------------------------- agent CLIs

_WARNED: set[str] = set()


def cloud_note(console: Console, agent) -> None:
    """Once per session per agent: say where the code goes."""
    spec = getattr(agent, "spec", None)
    if spec and spec.key not in _WARNED:
        _WARNED.add(spec.key)
        console.print(f"[yellow]☁ {spec.label}: your prompts and the code it reads are sent to {spec.provider}, "
                      f"under your own {spec.label} sign-in. offpilot itself stays local (/agent local).[/]")


def switch_agent(agent, key: str, ui: RichUI, console: Console, models: list[str]):
    """/agent and /model: a new conversation with another backend. Returns the agent now in use."""
    cfg, ws, perms = agent.cfg, agent.ws, agent.perms
    if key == "local":
        if not models:
            try:
                models[:] = connect(cfg, console, interactive=True)
            except SystemExit:
                return agent
        new = Agent(cfg, ws, perms, ui)
    elif key not in backends.AGENT_CLIS:
        console.print(f"[red]unknown agent {key!r}[/]: {', '.join(backends.AGENT_CLIS)} or local")
        return agent
    elif key not in backends.detect():
        console.print(f"[red]`{backends.AGENT_CLIS[key].argv[0]}` is not on PATH.[/] Install "
                      f"{backends.AGENT_CLIS[key].label} and sign in first.")
        return agent
    else:
        new = backends.make_agent(key, cfg, ws, perms, ui)
    if getattr(agent, "backend", False):
        agent.close()
    cfg.agent = "" if key == "local" else key
    path = config.save_choice("agent", cfg.agent)
    header(console, new)
    console.print(f"[dim]new conversation · saved to {path}[/]")
    cloud_note(console, new)
    return new


# ---------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="offpilot", description="A terminal coding agent for local LLMs.")
    p.add_argument("-p", "--prompt", help="run one task non-interactively and print the answer ('-' = stdin)")
    p.add_argument("-m", "--model", help="model name (see --list-models)")
    p.add_argument("--agent", choices=[*backends.AGENT_CLIS, "local"],
                   help="drive an installed, signed-in agent CLI instead of a local model (cloud)")
    p.add_argument("--base-url", help="OpenAI-compatible endpoint, e.g. http://localhost:11434/v1")
    p.add_argument("--mode", choices=MODES, help="permission mode (default: ask)")
    p.add_argument("-y", "--yes", action="store_true", help="approve every write and command (careful)")
    p.add_argument("--tools", choices=["auto", "native", "text"], help="tool-call protocol (default: auto)")
    p.add_argument("--think", choices=["none", "low", "medium", "high"],
                   help="reasoning effort for thinking models (none = off; faster)")
    p.add_argument("--context", type=int, help="context window in tokens the model runs with")
    p.add_argument("--no-clear", action="store_true", help="don't clear the screen on interactive start")
    p.add_argument("-C", "--cwd", type=Path, help="project folder (default: current directory)")
    p.add_argument("--list-models", action="store_true", help="list models of the local server and exit")
    p.add_argument("--version", action="version", version=f"offpilot {__version__}")
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    cfg = config.load()
    for key, val in (("model", args.model), ("base_url", args.base_url), ("mode", args.mode),
                     ("tool_mode", args.tools), ("context_tokens", args.context),
                     ("reasoning", args.think), ("agent", args.agent)):
        if val:
            setattr(cfg, key, val)
    root = (args.cwd or Path.cwd()).resolve()
    if not root.is_dir():
        raise SystemExit(f"offpilot: {root} is not a directory")

    prompt = args.prompt
    if prompt == "-" or (prompt is None and not sys.stdin.isatty() and not args.list_models):
        prompt = sys.stdin.read()
    oneshot = prompt is not None
    interactive = sys.stdin.isatty()
    if sys.stdout.isatty():
        # rich pins its width to $COLUMNS when set; on a real terminal ask the tty instead, per print,
        # so output follows resizes (some embedded terminals export a stale COLUMNS).
        os.environ.pop("COLUMNS", None)
        os.environ.pop("LINES", None)
    console = Console(file=TrimmedFile(sys.stderr if oneshot else sys.stdout))

    if cfg.agent == "local":
        cfg.agent = ""
    if cfg.agent and not args.list_models:
        spec = backends.AGENT_CLIS[cfg.agent]
        if cfg.agent not in backends.detect():
            console.print(f"[red]`{spec.argv[0]}` was not found on PATH.[/] offpilot drives an installed, "
                          f"signed-in {spec.label}; install it, {spec.login}, then try again "
                          "(or run offpilot --agent local).")
            raise SystemExit(1)
        models: list[str] = []
    else:
        models = connect(cfg, console, interactive and not oneshot and not args.list_models)
    if args.list_models:
        for m in models:
            print(m)
        return
    if not cfg.agent and not cfg.endpoint_is_local():
        console.print(f"[yellow]note: {cfg.base_url} is not on this machine; your code is sent there.[/]")

    ws = Workspace(root, cfg.shell_timeout, cfg.max_tool_output)
    perms = Permissions(cfg.mode, cfg.allow_commands)
    ui = RichUI(console, interactive=interactive, auto_yes=args.yes, oneshot=oneshot)
    agent = backends.make_agent(cfg.agent, cfg, ws, perms, ui) if cfg.agent else Agent(cfg, ws, perms, ui)

    if oneshot:
        cloud_note(console, agent)
        answer = run_turn(agent, ui, console, prompt.strip())
        if answer is None:
            raise SystemExit(1)
        out = Console(file=TrimmedFile(sys.stdout))
        if out.is_terminal:
            render_answer(out, answer)
        else:
            out.print(COPY_TAG.sub(lambda m: m[1].strip("\n"), answer), markup=False)
        return

    clear = interactive and not (args.no_clear or cfg.no_clear)
    start_screen(console, agent, clear=clear)
    cloud_note(console, agent)
    repl(agent, ui, console, models)
    if clear and console.is_terminal:
        console.clear()  # leave the terminal as clean as we found it (scrollback kept)
    console.print("[dim]bye[/]")

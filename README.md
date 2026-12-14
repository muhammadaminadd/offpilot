# offpilot

**An open, offline alternative to Copilot and Claude Code: a terminal coding agent for the models
running on your own machine.**

offpilot connects to Ollama, LM Studio, llama.cpp, vLLM or any other OpenAI-compatible server.
The model can read your project, search it, edit files and run commands, and you approve
every change. It is built for **small local models** (7B–32B) and small context windows:
tool calls work even when the model cannot do native function calling, and long sessions are
compacted automatically.

[![CI](https://github.com/muhammadaminadd/offpilot/actions/workflows/ci.yml/badge.svg)](https://github.com/muhammadaminadd/offpilot/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

```text
$ offpilot
              ██
          ████       offpilot 0.1.0
      ████████       qwen2.5-coder:7b · localhost:11434/v1
██████████████       ~/code/calc
      ████  ██       AGENTS.md loaded · mode ask · tools auto · /help
        ██
────────────────────────────────────────────────
ask › the add() function returns wrong results, fix it and run the tests
● read_file(calc.py)
  ⎿ read 12 lines
● edit_file(calc.py)
--- a/calc.py
+++ b/calc.py
@@ -1,3 +1,3 @@
 def add(a, b):
-    return a - b
+    return a + b
 Apply this change?  [y]es / [n]o / [a]lways (all edits, this session) · or type what to do instead › y
  ⎿ updated calc.py (12 lines)
● run(python -m pytest -q)
$ python -m pytest -q
 Run this command?  [y]es / [n]o / [a]lways (this command, this session) · or type what to do instead › a
  ⎿ exit code 0
    4 passed in 0.02s
Fixed add() in calc.py: it subtracted instead of adding. All 4 tests pass.
ask ›
```

The word before `›` is the permission mode; **Shift+Tab** cycles it (`ask` → `auto-edit` → `plan` → `yolo`).

## Why offpilot

| | offpilot | typical agent CLIs |
|---|---|---|
| Model never learned function calling | Works: tool calls are parsed from text (`<tool_call>`, Qwen3-Coder `<function=…>`, fenced or bare JSON) | Tool call is printed as text, the agent stalls |
| Server rejects the `tools` parameter | Switches to the text protocol automatically | Error |
| 8k context window | System prompt + tool schemas under 1k tokens (~400 in text mode), tool output truncated, old results shrunk, history summarised | Fills up after a few file reads |
| Small model edits with wrong indentation | `edit_file` matches ignoring whitespace and re-indents; precise hints when it fails | "old_string not found" loop |
| Network | Only the model endpoint you configured. No telemetry, no update checks | Varies |
| Dependencies | Python + `rich` + `prompt_toolkit` | Node / large dependency trees |

See [docs/DESIGN.md](docs/DESIGN.md) for how it compares with Aider, OpenCode and Goose.

## Install

Homebrew (macOS / Linux):

```bash
brew install muhammadaminadd/tap/offpilot
```

macOS / Linux, one-line script:

```bash
curl -fsSL https://raw.githubusercontent.com/muhammadaminadd/offpilot/main/install.sh | sh
```

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/muhammadaminadd/offpilot/main/install.ps1 | iex
```

Or with a Python tool installer you already have:

```bash
uv tool install git+https://github.com/muhammadaminadd/offpilot
pipx install git+https://github.com/muhammadaminadd/offpilot
```

You also need a model server. The easiest is [Ollama](https://ollama.com/download):

```bash
ollama pull qwen2.5-coder:7b        # ~4.7 GB; qwen2.5-coder:14b or :32b if you have the memory
OLLAMA_CONTEXT_LENGTH=16384 ollama serve
```

Ollama's default context window is small and it silently cuts longer prompts; offpilot detects the
real window and stays inside it, but 16k or more gives much better results.

## Use

```bash
cd your-project
offpilot                              # interactive session; picks a running server and asks for a model
offpilot -p "explain src/main.py"     # one task, answer on stdout (good for scripts)
git diff | offpilot -p -              # prompt from stdin
offpilot --list-models
offpilot --mode plan                  # read-only: the model can look but not touch
offpilot --think none                 # thinking models (qwen3.5, gpt-oss…): skip reasoning, 2× faster
offpilot --no-clear                   # keep the shell output on screen (offpilot clears it on start)
```

| Slash command | |
|---|---|
| `/model [name]` | pick a model or an agent CLI (remembered) |
| `/agent [name\|local]` | drive an installed agent CLI, or go back to local |
| `/mode [ask\|auto-edit\|plan\|yolo]` | permission mode; **Shift+Tab** cycles |
| `/undo` | revert the last file change |
| `/diff` | show `git diff` |
| `/compact` | summarise history to free context |
| `/clear` | new conversation, clears the screen |
| `/tokens` | context usage |
| `/init` | have the model write an `AGENTS.md` for the project |
| `/help`, `/exit` | |

**Enter** sends, **Esc Enter** adds a newline, **Ctrl+C** interrupts the model, **Ctrl+D** quits.

### Agent backends

Already signed in to Claude Code, Antigravity, Gemini CLI or Codex? offpilot can drive that CLI instead
of a local model, with the CLI's own login: no API keys, and offpilot never touches your credentials.
It only starts the installed command; the agent runs its own tools, and offpilot shows the stream and
asks you before each edit or command the agent wants (same y / n / a prompt and modes).

```bash
offpilot --agent claude      # Claude Code (claude, stream-json)
offpilot --agent agy         # Antigravity (agy acp)
offpilot --agent gemini      # Gemini CLI (gemini --acp)
offpilot --agent codex       # Codex, via the codex-acp adapter on PATH
offpilot --agent local       # back to a local model
```

`/agent` switches inside a session (new conversation) and `/model` lists local models plus the agent
CLIs found on PATH. **These are cloud agents**: your prompts and the code they read go to that provider;
offpilot marks them `☁` in the header and prompt and says so once per session. Not signed in? Run the
CLI yourself first (`claude` then `/login`, `agy login`, `gemini`, `codex login`). `/undo`, `/compact`
and `/tokens` are for local models; the agent keeps its own history.
The agent decides which actions need a permission request (Claude Code, for example, runs read-only
commands such as `ls` without asking); offpilot answers every request it gets.

### Project instructions

offpilot reads the first of `AGENTS.md`, `OFFPILOT.md`, `CLAUDE.md` or `.github/copilot-instructions.md`
at the project root and adds it to the system prompt. Put build/test commands and conventions there.

### Tools the model gets

`read_file`, `write_file`, `edit_file` (exact snippet replace), `list_files` (respects `.gitignore`),
`grep`, `run` (shell command in the project root), `git` (status/diff/log/show/branch/blame only).

### Safety

- Reads are free. Every **write shows a diff** and every **shell command** is shown before it runs;
  you answer **y**es, **n**o, **a**lways, or type what the model should do instead. Enter alone
  never approves anything.
- Modes: `ask` (default), `auto-edit` (edits without asking, commands still ask), `plan` (read-only),
  `yolo` (no questions; use only in a throwaway checkout).
- File tools cannot leave the project folder (symlinks included) or write inside `.git`.
- Shell commands run in the project root with a timeout and truncated output. They are **not**
  sandboxed: a command you approve can do anything you can. Read it before you say yes.
- In `-p` mode without a terminal, writes and commands are refused unless you pass `--yes` or a mode.
- offpilot talks only to the configured model endpoint and warns when that endpoint is not local.
  With `--agent`, the agent CLI does the talking, under its own login; offpilot marks it `☁`.

## Configuration

`~/.config/offpilot/config.toml` (Windows: `%APPDATA%\offpilot\config.toml`), all keys optional:

```toml
base_url = "http://localhost:11434/v1"   # empty = auto-detect Ollama / LM Studio / llama.cpp / vLLM
model = "qwen2.5-coder:14b"
api_key = ""                 # only if your server needs one
tool_mode = "auto"           # auto | native | text  (text = never send `tools`)
context_tokens = 16384       # the window your server runs the model with
temperature = 0.2
max_steps = 30               # tool calls per message
shell_timeout = 120          # seconds
max_tool_output = 8000       # characters of one tool result the model sees
mode = "ask"                 # ask | auto-edit | plan | yolo
reasoning = ""               # thinking models: none | low | medium | high (sent as reasoning_effort)
no_clear = false             # true = don't clear the screen on interactive start
agent = ""                   # claude | agy | gemini | codex = drive that agent CLI (cloud); "" = local
allow_commands = ["pytest*", "npm test*", "git status"]  # never asked; "*" = prefix, never matches ; | && > $()
```

Environment variables override the file: `OFFPILOT_BASE_URL`, `OFFPILOT_MODEL`, `OFFPILOT_API_KEY`,
`OFFPILOT_TOOL_MODE`, `OFFPILOT_CONTEXT`, `OFFPILOT_MODE`, `OFFPILOT_REASONING`, `OFFPILOT_NO_CLEAR=1`, `OFFPILOT_AGENT`. Command-line flags override both
(`offpilot --help`).

### Servers

| Server | Default URL | Notes |
|---|---|---|
| Ollama | `http://localhost:11434/v1` | set `OLLAMA_CONTEXT_LENGTH` |
| LM Studio | `http://localhost:1234/v1` | Developer tab → Start server |
| llama.cpp | `http://localhost:8080/v1` | start `llama-server` with `--jinja` for native tool calls |
| vLLM | `http://localhost:8000/v1` | `--enable-auto-tool-choice --tool-call-parser …` for native tool calls |

### Models that work well

Coding models with tool-call training do best: `qwen2.5-coder` (7B/14B/32B), `qwen3-coder`,
`qwen3`, `qwen3.5`, `devstral`, `gpt-oss`. Tested end to end: `qwen3.5:9b` on Ollama 0.40 (M4 Pro)
fixes a bug, writes pytest tests and runs them in 9–20 s, with native and text tool protocols.

Thinking models stream their reasoning separately; offpilot shows it dimmed while it waits and never
sends it back to the model. A reply that is only reasoning gets one nudge before offpilot gives up.

Known issue: Ollama aborts a reply (HTTP 500 "EOF") when a Qwen model writes its own tool-call tag
in plain text, e.g. while explaining a parser. offpilot escapes the tag in everything it sends, retries
once, then shows the partial answer with a note. Tiny models (≤3B) can answer questions about code but often
loop when editing; try `--mode plan` with them.

## Development

```bash
git clone https://github.com/muhammadaminadd/offpilot && cd offpilot
uv sync
uv run pytest        # uses a fake OpenAI-compatible server, no model needed
uv run ruff check .
uv run offpilot
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## O'zbekcha

**offpilot** — Copilot va Claude Code'ning ochiq, oflayn muqobili: terminalda ishlaydigan dasturlash
agenti, modeli esa sizning kompyuteringizda ishlaydi (Ollama, LM Studio, llama.cpp, vLLM). Kodingiz hech qayerga yuborilmaydi.

O'rnatish (macOS / Linux):

```bash
curl -fsSL https://raw.githubusercontent.com/muhammadaminadd/offpilot/main/install.sh | sh
ollama pull qwen2.5-coder:7b
cd loyihangiz && offpilot
```

Windows uchun PowerShell'da: `irm https://raw.githubusercontent.com/muhammadaminadd/offpilot/main/install.ps1 | iex`

Model fayllarni o'qiydi, qidiradi, o'zgartiradi va buyruqlarni ishga tushiradi. Har bir o'zgarish
oldin diff ko'rinishida ko'rsatiladi va sizdan ruxsat so'raladi (`y` / `n` / `a` = doim).
`/mode plan` — faqat o'qish rejimi, `/undo` — oxirgi o'zgarishni bekor qilish, `/help` — barcha
buyruqlar.

Claude Code, Antigravity (`agy`), Gemini CLI yoki Codex o'rnatilgan va kirilgan bo'lsa, offpilot
ularni ham boshqara oladi: `offpilot --agent claude` (yoki `agy`, `gemini`, `codex`), sessiya ichida
`/agent`. API kalit kerak emas, CLI o'z loginidan foydalanadi. Bu bulutli agentlar (`☁`): kod
o'sha provayderga yuboriladi. Kichik modellar (7B) va kichik kontekst oynasi uchun maxsus moslashtirilgan.

## License

[MIT](LICENSE)

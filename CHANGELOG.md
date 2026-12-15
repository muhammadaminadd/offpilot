# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Agent backends: `--agent claude|agy|gemini|codex` (config `agent`, `OFFPILOT_AGENT`) drives an
  installed, signed-in agent CLI (Claude Code, Antigravity, Gemini CLI, Codex via `codex-acp`) with its
  own login: no API keys. ACP client for agy/gemini/codex, stream-json for Claude Code. The agent's
  permission requests go through offpilot's approval prompt; Ctrl+C cancels the turn.
- `/agent` switches backend mid-session (new conversation); `/model` lists local models and the
  agent CLIs found on PATH.

- Text meant to be copied (translations, messages, prompts, commands) is asked for in `<copy>` tags and
  shown as a card (plain text on a filled background). Ctrl+O copies the last card to the clipboard,
  as the `⧉ copy Ctrl+O` corner of the card says; nothing is copied unless asked.
- If Ollama is installed but not running, offpilot starts `ollama serve` in the background (log in
  the config dir) instead of stopping with "no server found".

### Changed
- The `/model` and `/agent` pickers use arrow keys + Enter (Esc keeps the current choice);
  a numbered list remains when not in a terminal. Needs prompt_toolkit 3.0.52+.
- `/exit` and Ctrl+D clear the screen, the same as on start (`--no-clear` keeps it).
- Cloud agents are marked `☁ <agent>` in the header and prompt, with a one-time note per session on
  where the code goes.

## [1.0.0] - 2026-12-14

First public release.

### Added
- Startup header with a pixel paper-plane logo; plain, unboxed lines that re-wrap cleanly in narrow terminals.
- The interactive TUI clears the screen on start so the header is at the top (scrollback is kept);
  `--no-clear`, `no_clear = true` or `OFFPILOT_NO_CLEAR=1` turns it off.
- `reasoning` config / `--think none|low|medium|high` (sent as `reasoning_effort`); reasoning of thinking
  models is shown dimmed in the TUI and never sent back to the model.

### Changed
- Renamed from kodchi to offpilot: command `offpilot`, env vars `OFFPILOT_*`, config dir `offpilot`,
  project instructions file `OFFPILOT.md`.
- The permission mode is shown in the prompt (`ask ›`) and changes live with Shift+Tab; the bottom
  status bar was removed because it never rendered with cursor-position requests turned off.
- The model answers greetings and questions without tools and edits only when asked; it replies in
  the user's language and says what it is about to do before a tool call.
- Approval prompt is highlighted with `[y]es / [n]o / [a]lways`; Enter alone no longer approves.
- When a reply is only a tool call, the model's last thought is shown dimmed.
- Your own messages are shown as a block on a muted grey background (plain `›` text with `NO_COLOR`).
- `/clear` also clears the screen and scrollback and redraws the header.

### Fixed
- Greetings and small talk ("salom", "nima gap", "hi", …) get a text-only turn: no tools are offered,
  the reply is in the user's language, and thinking models skip reasoning for it.
- prompt_toolkit's "terminal doesn't support cursor position requests (CPR)" warning in embedded terminals.
- A turn that ended with reasoning only (no text, no tool call) silently ended the task; offpilot now
  nudges the model once and then explains.
- Ollama + Qwen 3.5 returned HTTP 500 "EOF" whenever `<tool_call` appeared in a message (file contents,
  the text-protocol prompt); it is now escaped, the text protocol uses `<tool>`, and a reply the server
  cannot parse is retried once and then shown partially.
- In `-p` mode a refused command told the model to "rerun with --yes", so it retried `pytest --yes`;
  the refusal now tells it not to retry.
- The context budget now follows Ollama's real window in both directions.

### Security
- Keys typed before an approval prompt appeared (e.g. extra Enter presses) could answer it. Pending input
  is now flushed before every prompt, and only an explicit `y`/`yes`/`a`/`always` approves.

## [0.1.0] - 2026-12-14 (internal preview, not published)

### Added
- Interactive terminal session with streaming output, markdown rendering, slash commands
  (`/help`, `/model`, `/mode`, `/undo`, `/diff`, `/compact`, `/clear`, `/tokens`, `/init`, `/exit`)
  and a status bar.
- One-shot mode: `offpilot -p "task"`, or the prompt from stdin.
- Auto-detection of Ollama, LM Studio, llama.cpp and vLLM on their default ports; model picker.
- Tools: `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, `run`, read-only `git`.
- Native OpenAI tool calling with automatic fallback to a text protocol; tool calls printed as text
  (`<tool_call>`, Qwen3-Coder `<function=…>`, fenced and bare JSON) are recognised in every mode.
- Permission modes `ask`, `auto-edit`, `plan`, `yolo`; diffs before writes; allow-always answers and
  `allow_commands` rules.
- Context management: tool output truncation, shrinking of old tool results, model-written summaries,
  detection of Ollama's real context window.
- Project instructions from `AGENTS.md` / `OFFPILOT.md` / `CLAUDE.md`.
- Installers for macOS/Linux (`install.sh`) and Windows (`install.ps1`), Homebrew formula draft.

[Unreleased]: https://github.com/muhammadaminadd/offpilot/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/muhammadaminadd/offpilot/releases/tag/v1.0.0

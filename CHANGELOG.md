# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-14

### Added
- Interactive terminal session with streaming output, markdown rendering, slash commands
  (`/help`, `/model`, `/mode`, `/undo`, `/diff`, `/compact`, `/clear`, `/tokens`, `/init`, `/exit`)
  and a status bar.
- One-shot mode: `kodchi -p "task"`, or the prompt from stdin.
- Auto-detection of Ollama, LM Studio, llama.cpp and vLLM on their default ports; model picker.
- Tools: `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, `run`, read-only `git`.
- Native OpenAI tool calling with automatic fallback to a text protocol; tool calls printed as text
  (`<tool_call>`, Qwen3-Coder `<function=…>`, fenced and bare JSON) are recognised in every mode.
- Permission modes `ask`, `auto-edit`, `plan`, `yolo`; diffs before writes; allow-always answers and
  `allow_commands` rules.
- Context management: tool output truncation, shrinking of old tool results, model-written summaries,
  detection of Ollama's real context window.
- Project instructions from `AGENTS.md` / `KODCHI.md` / `CLAUDE.md`.
- Installers for macOS/Linux (`install.sh`) and Windows (`install.ps1`), Homebrew formula draft.

[Unreleased]: https://github.com/muhammadaminadd/kodchi/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/muhammadaminadd/kodchi/releases/tag/v0.1.0

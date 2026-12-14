# offpilot — design

*offpilot* (offline + copilot) is an open terminal coding agent built for **local** models:
Ollama, LM Studio, llama.cpp `llama-server`, vLLM, or any other OpenAI-compatible endpoint.

## Who it is for

- Developers who want a Claude Code–style workflow (chat → the model reads, edits, runs) without
  sending code to a cloud API: privacy, offline work, air-gapped machines, no per-token cost.
- People on ordinary laptops running **7B–32B** models with **8k–32k** context windows.

## What already exists (Dec 2026)

| Tool | Strength | Weak spot with small local models |
|---|---|---|
| Aider | Mature, git-native, edit formats tuned per model | Whole-repo map and edit formats cost a lot of context; no shell agent loop by default |
| OpenCode | Polished TUI, many providers | Depends on native tool calling; issue tracker has many "model printed the tool call as text / hangs" reports with Qwen/Gemma via Ollama |
| Goose | MCP extensions, automation | Large system prompt and toolset; best with big models |
| Continue CLI, Cline | IDE-first | JSON tool-call parsing loops reported with qwen2.5-coder |

The recurring failure for local models is **not** the model: it is the client. Small models often
emit the tool call as plain text (`<tool_call>{…}</tool_call>`, a ```json block, or bare JSON)
instead of a native `tool_calls` field, some servers reject the `tools` parameter outright, and
4k–8k default context windows fill up after two file reads.

## What offpilot does differently

1. **Two tool-call protocols, one parser.** Native OpenAI `tools` when the server supports them;
   if the server rejects `tools` (or `tool_mode = "text"`), the tools are described in the system
   prompt and calls are parsed from text. In *both* modes the reply text is scanned for
   `<tool_call>` tags, fenced JSON and bare JSON objects, so a model that "prints" its call still
   works. Malformed JSON gets a precise error back so the model can retry.
2. **Small, forgiving tools.** 7 tools with short schemas (~500 tokens total). `edit_file` falls back
   to whitespace-tolerant matching and says exactly why a match failed; `read_file` returns
   numbered windows instead of whole files.
3. **Context budget first.** Every tool output is truncated (head+tail); old tool results are
   shrunk to one-line stubs before anything else; when the conversation still exceeds ~70% of
   the configured window it is summarised by the model (`/compact` does it on demand).
   `<think>` blocks of reasoning models are never kept in history.
4. **Safe by default.** Reads are free; every write shows a diff and every shell command asks
   (`y` / `n` / `a` = always). `plan` mode is read-only. Paths cannot leave the project folder.
   Shell commands have timeouts. The only network traffic is to the configured model endpoint:
   no telemetry, no update checks.
5. **Zero setup.** Detects a running Ollama / LM Studio / llama.cpp / vLLM on their default ports
   and lists their models. Config file + env vars for everything else.

## Stack

**Python ≥ 3.11**, two runtime dependencies: `rich` (markdown, syntax-highlighted diffs) and
`prompt_toolkit` (line editing, history, slash-command completion; works on Windows).
HTTP and SSE streaming use the standard library (`urllib`), so there is no HTTP-client dependency
and nothing that could phone home. Installs with one command via `uv tool install` or `pipx`
on macOS, Linux and Windows; `install.sh` / `install.ps1` bootstrap `uv` if needed.

Why not Node/Go/Rust: Python is preinstalled or one step away on every OS, the target audience
(people running local models) already has it, and a single-binary build is not needed for a
tool that is pure I/O glue.

## Shape

```
cli.py          argument parsing, REPL, slash commands, rendering
agent.py        turn loop: stream → parse tool calls → permission → execute → repeat; compaction
client.py       OpenAI-compatible streaming client, server/model discovery
toolcall.py     native-delta accumulation + text-protocol parser
tools.py        tool implementations, sandboxing, truncation, undo journal
permissions.py  modes (ask, auto-edit, plan, yolo) and allow-always rules
config.py       config file + env vars
backends.py     agent backends: drive an installed agent CLI (ACP, or Claude Code stream-json)
```

Tests run against a fake OpenAI-compatible HTTP server, so CI never needs a real model.

## Agent backends

`--agent claude|agy|gemini|codex` makes offpilot a front-end for an agent CLI that is already
installed and signed in. offpilot spawns the command and talks to it over stdio; it never reads
the CLI's tokens, never calls a provider API and needs no API key. The agent runs its own tools;
offpilot renders its stream (text, thought line, `● tool(...)`, diffs) and answers its permission
requests with the same approval prompt and rules as for local models (explicit y/n/a, typed-ahead
keys flushed, `plan` refuses, `yolo` allows, `auto-edit` allows edits).

- **ACP** (Agent Client Protocol, JSON-RPC 2.0 over stdio) for `agy acp`, `gemini --acp` and the
  `codex-acp` adapter: `initialize` (no fs/terminal capabilities, so the agent uses its own tools),
  `session/new`, `session/prompt`, `session/update` notifications, `session/request_permission`
  (mapped to allow_once / allow_always / reject_once), `session/cancel` on Ctrl+C.
- **Claude Code** has no built-in ACP server and the ACP adapter is an npm package, so offpilot
  uses `claude -p --input-format stream-json --output-format stream-json --permission-prompt-tool
  stdio`: partial-message deltas for streaming, `control_request can_use_tool` for approvals,
  `control_request interrupt` on Ctrl+C.

The child runs in its own process group (Ctrl+C reaches only offpilot, which cancels the turn),
its stderr is kept for error messages, and it is closed on `/clear`, `/agent` and exit. A cancel
that does not finish in 5 s kills the child; the next message starts a new conversation.

Privacy: the default stays local. With a cloud agent the header and the prompt show `☁ <agent>`,
and offpilot says once per session which provider receives the code.

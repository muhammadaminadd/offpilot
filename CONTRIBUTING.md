# Contributing

Thanks for helping! Bug reports with the model name, server (Ollama / LM Studio / …) and a short
transcript are the most useful thing you can send: most problems with local models are about how a
specific model formats its tool calls.

## Setup

```bash
uv sync
uv run pytest
uv run ruff check .
```

The tests start a fake OpenAI-compatible server (`tests/conftest.py`), so no model or GPU is needed.
To reproduce a model's odd output, script it with `fake_model.script({"text": "..."})` and add a test.

## Layout

| file | role |
|---|---|
| `src/offpilot/cli.py` | arguments, REPL, slash commands, rendering |
| `src/offpilot/agent.py` | the loop, permissions check, context compaction |
| `src/offpilot/client.py` | OpenAI-compatible streaming client and server discovery |
| `src/offpilot/toolcall.py` | native and text tool-call parsing |
| `src/offpilot/tools.py` | the tools, path confinement, undo journal |
| `src/offpilot/permissions.py` | permission modes and allow rules |

## Guidelines

- Keep runtime dependencies at `rich` and `prompt_toolkit`. HTTP uses the standard library.
- Every token in the system prompt and tool schemas is paid on every request: keep them short.
- Never add network calls other than to the configured model endpoint.
- New behaviour comes with a test. Run `ruff check` before pushing.
- Small, focused pull requests with a clear description.

"""Configuration: defaults < config file < environment variables < CLI flags."""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


def config_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "offpilot"


@dataclass
class Config:
    base_url: str = ""  # empty = auto-detect a local server
    model: str = ""  # empty = ask / first available
    api_key: str = ""  # most local servers ignore it
    tool_mode: str = "auto"  # auto | native | text
    context_tokens: int = 16384  # window you run the model with
    temperature: float = 0.2
    max_steps: int = 30  # tool calls per user message
    shell_timeout: int = 120  # seconds
    max_tool_output: int = 8000  # characters kept from one tool result
    mode: str = "ask"  # ask | auto-edit | plan | yolo
    allow_commands: list[str] = field(default_factory=list)  # exact commands never asked
    request_timeout: int = 600  # seconds for one model reply
    reasoning: str = ""  # thinking models: none | low | medium | high; empty = server default
    no_clear: bool = False  # interactive start: keep the screen instead of clearing it
    agent: str = ""  # empty = local model; claude | agy | gemini | codex = drive that installed agent CLI

    def endpoint_is_local(self) -> bool:
        from urllib.parse import urlparse

        host = urlparse(self.base_url).hostname or ""
        return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local")


ENV = {
    "base_url": "OFFPILOT_BASE_URL",
    "model": "OFFPILOT_MODEL",
    "api_key": "OFFPILOT_API_KEY",
    "tool_mode": "OFFPILOT_TOOL_MODE",
    "context_tokens": "OFFPILOT_CONTEXT",
    "mode": "OFFPILOT_MODE",
    "reasoning": "OFFPILOT_REASONING",
    "no_clear": "OFFPILOT_NO_CLEAR",
    "agent": "OFFPILOT_AGENT",
}


def load(path: Path | None = None) -> Config:
    cfg = Config()
    path = path or config_dir() / "config.toml"
    if path.is_file():
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        _apply(cfg, data, str(path))
    env = {k: os.environ[v] for k, v in ENV.items() if os.environ.get(v)}
    _apply(cfg, env, "environment")
    return cfg


def _apply(cfg: Config, data: dict, source: str) -> None:
    types = {f.name: f.type for f in fields(cfg)}
    for key, value in data.items():
        if key not in types:
            raise SystemExit(f"offpilot: unknown config key {key!r} in {source}")
        current = getattr(cfg, key)
        try:
            if isinstance(current, bool):
                value = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
            elif isinstance(current, list):
                pass
            elif isinstance(current, int):
                value = int(value)
            elif isinstance(current, float):
                value = float(value)
        except ValueError:
            raise SystemExit(f"offpilot: bad value for {key!r} in {source}: {value!r}") from None
        setattr(cfg, key, value)
    if cfg.tool_mode not in ("auto", "native", "text"):
        raise SystemExit(f"offpilot: tool_mode must be auto, native or text (got {cfg.tool_mode!r})")
    if cfg.reasoning not in ("", "none", "low", "medium", "high"):
        raise SystemExit(f"offpilot: reasoning must be none, low, medium or high (got {cfg.reasoning!r})")
    if cfg.agent not in ("", "local", "claude", "agy", "gemini", "codex"):
        raise SystemExit(f"offpilot: agent must be claude, agy, gemini, codex or local (got {cfg.agent!r})")
    if cfg.agent == "local":
        cfg.agent = ""
    if cfg.mode not in ("ask", "auto-edit", "plan", "yolo"):
        raise SystemExit(f"offpilot: mode must be ask, auto-edit, plan or yolo (got {cfg.mode!r})")


def save_choice(key: str, value: str) -> Path:
    """Persist one string setting (used by /model) without touching the rest of the file."""
    path = config_dir() / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    lines = [ln for ln in lines if ln.split("=")[0].strip() != key]
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    lines.append(f'{key} = "{escaped}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path

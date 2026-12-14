"""Who may do what. Reads are always allowed; writes and shell commands depend on the mode.

Modes:
  ask        ask before every write and every shell command (default)
  auto-edit  file edits are applied without asking; shell commands still ask
  plan       read-only: writes and shell commands are refused
  yolo       everything is allowed (only use in a disposable checkout)
"""

from __future__ import annotations

from .tools import READ_TOOLS, SHELL_TOOLS, WRITE_TOOLS

MODES = ("ask", "auto-edit", "plan", "yolo")
_SHELL_META = set(";&|<>$`\n\r") | {"(", ")"}


class Permissions:
    def __init__(self, mode: str = "ask", allow_commands: list[str] | None = None):
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}")
        self.mode = mode
        self.allow_commands = list(allow_commands or [])
        self.allow_edits = False  # set by "always" on an edit

    def decide(self, tool: str, args: dict) -> str:
        """Return 'allow', 'ask', or 'deny: <reason for the model>'."""
        if tool in READ_TOOLS:
            return "allow"
        if tool not in WRITE_TOOLS | SHELL_TOOLS:
            return "allow"  # unknown tools fail later with a clear error
        if self.mode == "plan":
            return ("deny: plan mode is read-only. Do not change files or run commands; "
                    "explain the plan and the exact changes instead.")
        if self.mode == "yolo":
            return "allow"
        if tool in WRITE_TOOLS:
            return "allow" if self.mode == "auto-edit" or self.allow_edits else "ask"
        return "allow" if self.command_allowed(str(args.get("command", ""))) else "ask"

    def command_allowed(self, command: str) -> bool:
        command = command.strip()
        for rule in self.allow_commands:
            rule = rule.strip()
            if rule.endswith("*"):
                # prefix rules never match chained or redirected commands
                if command.startswith(rule[:-1]) and not (_SHELL_META & set(command)):
                    return True
            elif command == rule:
                return True
        return False

    def remember(self, tool: str, args: dict) -> None:
        """The user answered 'always' for this call."""
        if tool in WRITE_TOOLS:
            self.allow_edits = True
        elif tool in SHELL_TOOLS:
            self.allow_commands.append(str(args.get("command", "")).strip())

    def cycle(self) -> str:
        self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]
        return self.mode

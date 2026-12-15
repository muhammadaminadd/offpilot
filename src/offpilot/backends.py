"""Agent backends: drive an installed, signed-in agent CLI (Claude Code, Antigravity, Gemini, Codex).

offpilot only spawns the CLI and talks to it over stdio; the CLI uses its own login and runs its own
tools. offpilot is the UI: streamed text, the thought line, tool calls, diffs and the approval prompt.

Two protocols:
  ACP (Agent Client Protocol, https://agentclientprotocol.com): JSON-RPC 2.0 over stdio. Used for
      `agy acp`, `gemini --acp` and the `codex-acp` adapter.
  Claude Code stream-json: `claude -p --input-format stream-json --output-format stream-json`, with
      permission prompts sent to offpilot as `control_request` / `can_use_tool` messages.
"""

from __future__ import annotations

import atexit
import contextlib
import itertools
import json
import os
import queue
import shutil
import subprocess
import threading
import weakref
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .agent import COPY_HINT
from .client import ModelError
from .config import Config
from .permissions import Permissions
from .toolcall import ToolCall
from .tools import Change, Workspace


@dataclass(frozen=True)
class AgentCLI:
    key: str
    label: str
    provider: str
    argv: tuple[str, ...]
    protocol: str  # "acp" | "claude"
    login: str  # what the user runs themselves to sign in


AGENT_CLIS = {
    a.key: a for a in (
        AgentCLI("claude", "Claude Code", "Anthropic",
                 ("claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                  "--verbose", "--include-partial-messages", "--permission-prompt-tool", "stdio",
                  "--append-system-prompt", COPY_HINT),
                 "claude", "run `claude` in a terminal and sign in with /login"),
        AgentCLI("agy", "Antigravity", "Google", ("agy", "acp"), "acp", "run `agy login` in a terminal"),
        AgentCLI("gemini", "Gemini CLI", "Google", ("gemini", "--acp"), "acp",
                 "run `gemini` in a terminal and sign in"),
        AgentCLI("codex", "Codex", "OpenAI", ("codex-acp",), "acp",
                 "install the codex-acp adapter and run `codex login` in a terminal"),
    )
}


def detect() -> list[str]:
    """Agent CLIs found on PATH."""
    return [k for k, a in AGENT_CLIS.items() if shutil.which(a.argv[0])]


def make_agent(key: str, cfg: Config, ws: Workspace, perms: Permissions, ui) -> CliAgent:
    spec = AGENT_CLIS[key]
    return (ClaudeAgent if spec.protocol == "claude" else AcpAgent)(spec, cfg, ws, perms, ui)


# ---------------------------------------------------------------- child process

class Died(ModelError):
    pass


_LIVE: weakref.WeakSet = weakref.WeakSet()
atexit.register(lambda: [c.close() for c in list(_LIVE)])


class Child:
    """The agent CLI process: NDJSON on stdin/stdout, stderr kept (last lines) for error messages."""

    def __init__(self, argv: list[str], cwd: Path, label: str):
        exe = shutil.which(argv[0])
        if not exe:
            raise ModelError(f"`{argv[0]}` is not installed or not on PATH")
        # Own process group: the terminal's Ctrl+C reaches offpilot only, which then cancels the turn.
        kw = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
              else {"start_new_session": True})
        self.label = label
        self.p = subprocess.Popen([exe, *argv[1:]], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                  bufsize=1, **kw)
        self.q: queue.Queue = queue.Queue()
        self.err: deque[str] = deque(maxlen=30)
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        _LIVE.add(self)

    def _read_out(self):
        for line in self.p.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                self.err.append(line.rstrip())  # stray log line on stdout
                continue
            if isinstance(msg, dict):
                self.q.put(msg)
        self.q.put(None)

    def _read_err(self):
        for line in self.p.stderr:
            self.err.append(line.rstrip())

    def send(self, obj: dict) -> None:
        try:
            self.p.stdin.write(json.dumps(obj) + "\n")
            self.p.stdin.flush()
        except (OSError, ValueError):
            raise self.died() from None

    def get(self, timeout: float | None = None) -> dict | None:
        """Next message; None on timeout. Polls so Ctrl+C is handled promptly on every OS."""
        waited = 0.0
        while timeout is None or waited < timeout:
            try:
                msg = self.q.get(timeout=0.2)
            except queue.Empty:
                waited += 0.2
                continue
            if msg is None:
                self.q.put(None)
                raise self.died()
            return msg
        return None

    def died(self) -> Died:
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.p.wait(2)
        tail = "\n".join(ln for ln in self.err if ln.strip())[-1500:]
        return Died(f"{self.label} stopped (exit code {self.p.returncode})" + (f":\n{tail}" if tail else ""))

    def close(self) -> None:
        _LIVE.discard(self)
        if self.p.poll() is None:
            with contextlib.suppress(OSError):
                self.p.stdin.close()
            self.p.terminate()
            try:
                self.p.wait(3)
            except subprocess.TimeoutExpired:
                self.p.kill()


# ---------------------------------------------------------------- shared turn logic

EDIT_KINDS = {"edit", "delete", "move", "Edit", "Write", "MultiEdit", "NotebookEdit"}
READ_KINDS = {"read", "Read"}


class CliAgent:
    """Same surface the REPL uses on the local Agent: run(), reset(), cfg, ws, perms."""

    backend = True

    def __init__(self, spec: AgentCLI, cfg: Config, ws: Workspace, perms: Permissions, ui):
        self.spec, self.cfg, self.ws, self.perms, self.ui = spec, cfg, ws, perms, ui
        self.child: Child | None = None
        self.calls: dict[str, ToolCall] = {}
        self.shown_diff: set[str] = set()
        self.messages: list[dict] = []  # the CLI keeps the real history

    # -- lifecycle --
    def ensure_started(self) -> None:
        if self.child is None or self.child.p.poll() is not None:
            self.child = Child(list(self.spec.argv), self.ws.root, self.spec.label)
            self.fresh = True
            try:
                self.start()
            except BaseException:
                self.close()
                raise

    def start(self) -> None: ...

    def reset(self) -> None:
        self.close()  # a new process is a new conversation

    def close(self) -> None:
        if self.child:
            self.child.close()
            self.child = None

    def compact(self) -> bool:
        return False

    def tokens(self) -> int:
        return 0

    def login_error(self, detail: str) -> ModelError:
        return ModelError(f"{self.spec.label} needs a sign-in ({detail.strip()[:200]}). "
                          f"offpilot never handles your login: {self.spec.login}, then try again.")

    # -- streaming into the UI --
    def run(self, text: str) -> str:
        self.ensure_started()
        self.segment, self.streaming = "", False
        self._begin()
        try:
            self.turn(text)
        except KeyboardInterrupt:
            getattr(self.ui, "stop", lambda: None)()
            self.cancel()
            raise
        except ModelError:
            getattr(self.ui, "stop", lambda: None)()
            if self.child and self.child.p.poll() is not None:
                self.child = None  # restart (new conversation) next time
            raise
        self.ui.end_stream(self.segment)
        self.streaming = False
        return self.segment

    def _begin(self):
        if not self.streaming:
            self.ui.begin_stream()
            self.streaming, self.segment = True, ""

    def text(self, chunk: str) -> None:
        self._begin()
        self.segment += chunk
        self.ui.on_text(chunk)

    def thought(self, chunk: str) -> None:
        self._begin()
        self.ui.on_reasoning(chunk)

    def _end(self):
        if self.streaming:
            self.ui.end_stream(self.segment)
            self.streaming = False

    def tool_start(self, tid: str, name: str, args: dict, change: Change | None) -> None:
        self._end()
        if isinstance(args.get("path"), str) and Path(args["path"]).is_absolute():
            args = {**args, "path": self.change_for(args["path"], None, "").rel}
        call = ToolCall(name, args, id=tid)
        self.calls[tid] = call
        self.ui.on_tool_start(call, change)
        if change is not None:
            self.shown_diff.add(tid)

    def tool_diff(self, tid: str, change: Change) -> None:
        if tid in self.calls and tid not in self.shown_diff:
            self.shown_diff.add(tid)
            if console := getattr(self.ui, "console", None):  # RichUI; test UIs have none
                from .cli import render_diff

                console.print(render_diff(change))

    def tool_done(self, tid: str, result: str, kind: str = "") -> None:
        call = self.calls.pop(tid, None)
        if call is None:
            return
        self._end()
        shown = ToolCall("read_file" if kind in READ_KINDS else call.name, call.args, id=tid)
        self.ui.on_tool_result(shown, result or "done")

    def approve(self, tid: str, name: str, kind: str, key: str, change: Change | None = None) -> str:
        """offpilot's own approval rules for a request from the agent: 'allow', 'always', 'deny[:user's words]'
        or 'refuse:<why>' (the mode forbids it; nobody was asked)."""
        self._end()
        if tid not in self.calls:
            self.tool_start(tid, name, _args(key, change), change)
        tool = "edit_file" if kind in EDIT_KINDS else "run"
        decision = self.perms.decide(tool, {"command": key})
        if decision.startswith("deny"):
            return "refuse:" + decision.split(":", 1)[1].strip()
        if decision == "allow":
            return "allow"
        answer = self.ui.confirm(self.calls[tid], change)
        if answer == "a":
            self.perms.remember(tool, {"command": key})
            return "always"
        if answer == "y":
            return "allow"
        return "deny" + (":" + answer[2:] if answer.startswith("n:") else "")

    def change_for(self, path: str, old: str | None, new: str) -> Change:
        p = Path(path)
        p = p if p.is_absolute() else self.ws.root / p
        try:
            rel = p.resolve().relative_to(self.ws.root.resolve()).as_posix()
        except ValueError:
            rel = str(p)
        return Change(p, rel, old, new)


def _args(key: str, change: Change | None) -> dict:
    return {"path": change.rel} if change is not None else {"command": key}


# ---------------------------------------------------------------- ACP

class RpcError(ModelError):
    def __init__(self, err: dict):
        super().__init__(str(err.get("message") or err))
        self.code = err.get("code")
        self.data = err.get("data")


class AcpAgent(CliAgent):
    def __init__(self, *a):
        super().__init__(*a)
        self.ids = itertools.count(1)
        self.session = ""
        self.pending_perm: object = None
        self.feedback = ""
        self.kinds: dict[str, str] = {}

    def start(self) -> None:
        self.request("initialize", {
            "protocolVersion": 1,
            # No fs/terminal capabilities: the agent reads, writes and runs commands itself.
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": "offpilot", "version": __version__},
        }, timeout=60)
        try:
            res = self.request("session/new", {"cwd": str(self.ws.root), "mcpServers": []}, timeout=120)
        except RpcError as e:
            if e.code == -32000 or "auth" in str(e).lower():
                raise self.login_error(str(e)) from None
            raise
        self.session = res["sessionId"]

    def request(self, method: str, params: dict, timeout: float | None = None) -> dict:
        rid = next(self.ids)
        self.child.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = self.child.get(timeout)
            if msg is None:
                raise ModelError(f"{self.spec.label} did not answer {method} in {timeout:.0f}s")
            if msg.get("id") == rid and "method" not in msg:
                if "error" in msg:
                    raise RpcError(msg["error"])
                return msg.get("result") or {}
            self.dispatch(msg)

    def turn(self, text: str) -> None:
        self.feedback = ""
        if self.fresh:  # ACP has no system prompt: the hint rides on the first message
            text, self.fresh = f"(offpilot: {COPY_HINT})\n\n{text}", False
        res = self.request("session/prompt", {"sessionId": self.session,
                                              "prompt": [{"type": "text", "text": text}]})
        if res.get("stopReason") == "refusal":
            self.ui.notice(f"{self.spec.label} refused this request")
        elif res.get("stopReason") in ("max_tokens", "max_turn_requests"):
            self.ui.notice(f"{self.spec.label} stopped: {res['stopReason']}")
        if self.feedback:  # the user declined with words: pass them on as the next message
            fb, self.feedback = self.feedback, ""
            self.turn(f"I declined that action. {fb}")

    def cancel(self) -> None:
        child = self.child
        if not child:
            return
        try:
            if self.pending_perm is not None:
                self.reply(self.pending_perm, {"outcome": {"outcome": "cancelled"}})
            child.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.session}})
            # Wait briefly for the prompt to finish with stopReason "cancelled"; keep the conversation.
            while (msg := child.get(5)) is not None:
                if "method" in msg:
                    if msg["method"] == "session/request_permission":
                        self.reply(msg["id"], {"outcome": {"outcome": "cancelled"}})
                    continue
                if "stopReason" in (msg.get("result") or {}) or "error" in msg:
                    return
        except ModelError:
            pass
        self.close()  # did not stop in time: kill it; the next message starts a new conversation
        self.ui.notice(f"{self.spec.label} did not stop in time; it was closed (new conversation next)")

    def reply(self, rid, result: dict) -> None:
        self.child.send({"jsonrpc": "2.0", "id": rid, "result": result})

    def dispatch(self, msg: dict) -> None:
        method = msg.get("method")
        if method == "session/update":
            self.update(msg["params"].get("update", {}))
        elif method == "session/request_permission":
            self.permission(msg["id"], msg["params"])
        elif "id" in msg and method:
            self.child.send({"jsonrpc": "2.0", "id": msg["id"],
                             "error": {"code": -32601, "message": f"offpilot does not support {method}"}})

    def update(self, u: dict) -> None:
        kind = u.get("sessionUpdate")
        content = u.get("content")
        if kind == "agent_message_chunk" and isinstance(content, dict) and content.get("type") == "text":
            self.text(content.get("text", ""))
        elif kind == "agent_thought_chunk" and isinstance(content, dict) and content.get("type") == "text":
            self.thought(content.get("text", ""))
        elif kind == "tool_call":
            tid = u.get("toolCallId", "")
            change = self.diff_of(u.get("content"))
            self.kinds[tid] = u.get("kind", "")
            self.tool_start(tid, _title(u), _acp_args(u, change), change)
            self.finish_if_done(tid, u)
        elif kind == "tool_call_update":
            tid = u.get("toolCallId", "")
            if (change := self.diff_of(u.get("content"))) is not None:
                self.tool_diff(tid, change)
            self.finish_if_done(tid, u)

    def finish_if_done(self, tid: str, u: dict) -> None:
        status = u.get("status")
        if status not in ("completed", "failed"):
            return
        out = "\n".join(c["content"].get("text", "") for c in u.get("content") or []
                        if c.get("type") == "content" and isinstance(c.get("content"), dict))
        if not out and isinstance(u.get("rawOutput"), str):
            out = u["rawOutput"]
        if status == "failed":
            out = "Error: " + (out or "failed")
        self.tool_done(tid, out, self.kinds.pop(tid, ""))

    def diff_of(self, content) -> Change | None:
        for c in content or []:
            if isinstance(c, dict) and c.get("type") == "diff" and c.get("path"):
                return self.change_for(c["path"], c.get("oldText"), c.get("newText") or "")
        return None

    def permission(self, rid, params: dict) -> None:
        tc = params.get("toolCall") or {}
        tid = tc.get("toolCallId", "")
        options = params.get("options") or []
        change = self.diff_of(tc.get("content"))
        if change is not None:
            self.tool_diff(tid, change)
        kind = tc.get("kind") or self.kinds.get(tid, "")
        raw = tc.get("rawInput") or {}
        key = str(raw.get("command") or tc.get("title") or self.calls.get(tid, ToolCall("?")).name)
        self.pending_perm = rid
        try:
            verdict = self.approve(tid, _title(tc) if tc.get("title") or tc.get("kind") else key, kind, key, change)
        finally:
            self.pending_perm = None
        wanted = {"allow": ("allow_once", "allow_always"), "always": ("allow_always", "allow_once")}.get(
            verdict, ("reject_once", "reject_always"))
        option = next((o for w in wanted for o in options if o.get("kind") == w), None)
        if option is None:
            self.reply(rid, {"outcome": {"outcome": "cancelled"}})
            return
        if verdict.startswith("deny:"):
            self.feedback = verdict[5:].strip()
        self.reply(rid, {"outcome": {"outcome": "selected", "optionId": option["optionId"]}})


ACP_KINDS = {"read", "edit", "delete", "move", "search", "execute", "fetch"}


def _title(u: dict) -> str:
    """`Edit(calc.py)` style: the ACP kind as the name when known (titles like "File calc.py" repeat the path)."""
    if u.get("kind") in ACP_KINDS:
        return u["kind"].capitalize()
    return str(u.get("title") or u.get("kind") or "tool").replace("\n", " ")


def _acp_args(u: dict, change: Change | None) -> dict:
    if change is not None:
        return {"path": change.rel}
    raw = u.get("rawInput") if isinstance(u.get("rawInput"), dict) else {}
    for k in ("command", "path", "file_path", "pattern", "query", "url"):
        if raw.get(k):
            return {"path" if k == "file_path" else k: raw[k]}
    locs = u.get("locations") or []
    return {"path": locs[0]["path"]} if locs and isinstance(locs[0], dict) and locs[0].get("path") else {}


# ---------------------------------------------------------------- Claude Code stream-json

class ClaudeAgent(CliAgent):
    def __init__(self, *a):
        super().__init__(*a)
        self.req = itertools.count(1)
        self.result = ""

    def start(self) -> None:
        self.child.send({"type": "control_request", "request_id": f"offpilot_{next(self.req)}",
                         "request": {"subtype": "initialize"}})

    def turn(self, text: str) -> None:
        self.child.send({"type": "user", "message": {"role": "user", "content": text}})
        while True:
            if self.handle(self.child.get()):
                return

    def cancel(self) -> None:
        child = self.child
        if not child:
            return
        try:
            child.send({"type": "control_request", "request_id": f"offpilot_{next(self.req)}",
                        "request": {"subtype": "interrupt"}})
            while (msg := child.get(5)) is not None:
                if msg.get("type") == "result":
                    return
                if msg.get("type") == "control_request":
                    self.deny(msg, "interrupted by the user")
        except ModelError:
            pass
        self.close()
        self.ui.notice("Claude Code did not stop in time; it was closed (new conversation next)")

    def deny(self, msg: dict, why: str) -> None:
        self.respond(msg, {"behavior": "deny", "message": why, "interrupt": False})

    def respond(self, msg: dict, response: dict) -> None:
        self.child.send({"type": "control_response", "response": {
            "subtype": "success", "request_id": msg.get("request_id"), "response": response}})

    def handle(self, msg: dict) -> bool:
        """One stream-json message; True when the turn is over."""
        t = msg.get("type")
        if msg.get("parent_tool_use_id"):
            return False  # a subagent's inner steps: its Task call already shows
        if t == "stream_event":
            d = (msg.get("event") or {}).get("delta") or {}
            if d.get("type") == "text_delta":
                self.text(d.get("text", ""))
            elif d.get("type") == "thinking_delta":
                self.thought(d.get("thinking", ""))
        elif t == "assistant":
            for b in (msg.get("message") or {}).get("content") or []:
                if b.get("type") == "tool_use":
                    self.tool_start(b.get("id", ""), b.get("name", "tool"), _claude_args(b.get("input") or {}),
                                    self.claude_change(b.get("name", ""), b.get("input") or {}))
        elif t == "user":
            content = (msg.get("message") or {}).get("content")
            for b in content if isinstance(content, list) else []:
                if b.get("type") == "tool_result":
                    out = _text_of(b.get("content"))
                    call = self.calls.get(b.get("tool_use_id", ""))
                    self.tool_done(b.get("tool_use_id", ""), ("Error: " + out) if b.get("is_error") else out,
                                   call.name if call else "")
        elif t == "control_request":
            self.can_use_tool(msg)
        elif t == "result":
            if msg.get("is_error") or str(msg.get("subtype", "")).startswith("error"):
                detail = str(msg.get("result") or msg.get("subtype") or "error")
                if "login" in detail.lower() or "api key" in detail.lower() or "auth" in detail.lower():
                    raise self.login_error(detail)
                raise ModelError(f"Claude Code: {detail[:500]}")
            return True
        return False

    def can_use_tool(self, msg: dict) -> None:
        r = msg.get("request") or {}
        if r.get("subtype") != "can_use_tool":
            return self.child.send({"type": "control_response", "response": {
                "subtype": "error", "request_id": msg.get("request_id"),
                "error": f"offpilot does not support {r.get('subtype')}"}})
        name, inp = r.get("tool_name", "tool"), r.get("input") or {}
        tid = r.get("tool_use_id") or f"perm_{msg.get('request_id')}"
        key = str(inp.get("command") or inp.get("file_path") or inp.get("url") or name)
        change = self.claude_change(name, inp)
        try:
            verdict = self.approve(tid, name, name, key, change)
        except KeyboardInterrupt:
            self.deny(msg, "interrupted by the user")
            raise
        if verdict in ("allow", "always"):
            self.respond(msg, {"behavior": "allow", "updatedInput": inp})
        else:
            if verdict.startswith("refuse:"):
                return self.deny(msg, verdict[7:])
            why = verdict[5:].strip() if verdict.startswith("deny:") else ""
            self.deny(msg, "The user declined this action." + (f" They said: {why}" if why else ""))

    def claude_change(self, name: str, inp: dict) -> Change | None:
        path = inp.get("file_path")
        if not path:
            return None
        if name == "Edit":
            return self.change_for(path, inp.get("old_string", ""), inp.get("new_string", ""))
        if name == "Write":
            p = Path(path)
            old = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None
            return self.change_for(path, old, inp.get("content", ""))
        return None


def _claude_args(inp: dict) -> dict:
    for k in ("command", "file_path", "pattern", "url", "description"):
        if inp.get(k):
            return {"path" if k == "file_path" else "command" if k == "description" else k: inp[k]}
    return {}


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""

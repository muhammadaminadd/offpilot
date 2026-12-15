"""The agent loop: stream a reply, extract tool calls, check permissions, run tools, repeat."""

from __future__ import annotations

import json
import platform
import re
from pathlib import Path
from typing import Protocol

from . import client
from .config import Config
from .permissions import Permissions
from .toolcall import ToolCall, from_native, merge_deltas, parse_text, strip_think
from .tools import TOOL_NAMES, WRITE_TOOLS, Change, ToolError, Workspace, openai_tools, text_protocol_doc, truncate

INSTRUCTION_FILES = ("AGENTS.md", "OFFPILOT.md", "CLAUDE.md", ".github/copilot-instructions.md")
COPY_HINT = ("When the user asks for text they will copy and paste elsewhere (a translation, a message, "
             "a prompt, a command, a snippet), put exactly that text between <copy> and </copy>, with no "
             "quotes and no markdown inside: offpilot shows it as a card with a copy button. Use it only for "
             "such text. Example: user: translate to English: rahmat, ertaga ko'rishamiz -> you: "
             "<copy>Thank you, see you tomorrow.</copy>")
SUMMARY_PREFIX = "Summary of the earlier conversation:\n"
NUDGE = "(offpilot: your last reply was empty. Continue the task: call a tool, or give your final answer.)"
PARSE_NUDGE = ("(offpilot: the model server could not parse your last reply and dropped it. Reply again; to "
               "mention tool-call tags in prose, write tool_call without angle brackets.)")


# Small talk gets a text-only turn: no tools are offered, so a small model cannot "helpfully" start
# exploring the project. Short yes/no words are left out on purpose: they may answer the model.
SMALL_TALK = {
    "Uzbek (Latin script)": {
        "salom", "assalomu alaykum", "assalom", "salom alaykum", "nima gap", "nima gaplar", "qalaysan",
        "qalesan", "qalaysiz", "yaxshimisiz", "yaxshimisan", "ishlar qalay", "yaxshi", "rahmat",
        "katta rahmat", "xayr", "hayr", "kim san", "kimsan", "sen kimsan", "siz kimsiz"},
    "English": {
        "hi", "hello", "hey", "yo", "sup", "whats up", "how are you", "how r u", "good morning",
        "good evening", "good night", "thanks", "thank you", "bye", "who are you"},
    "Russian": {"привет", "здравствуйте", "как дела", "спасибо", "пока", "кто ты"},
}
_PHRASES = sorted(((p.split(), lang) for lang, ps in SMALL_TALK.items() for p in ps), key=lambda x: -len(x[0]))


def small_talk_language(text: str) -> str | None:
    """Return the language if the message is only greetings/thanks (e.g. "salom, nima gap?")."""
    words = re.sub(r"[^\w\s]", " ", text.lower().replace("'", "").replace("’", "")).split()
    if not words or len(words) > 6:
        return None
    lang, i = None, 0
    while i < len(words):
        for phrase, phrase_lang in _PHRASES:
            if words[i:i + len(phrase)] == phrase:
                lang = lang or phrase_lang
                i += len(phrase)
                break
        else:
            return None
    return lang


class UI(Protocol):
    def begin_stream(self) -> None: ...
    def on_text(self, chunk: str) -> None: ...
    def on_reasoning(self, chunk: str) -> None: ...
    def end_stream(self, text: str) -> None: ...
    def on_tool_start(self, call: ToolCall, change: Change | None) -> None: ...
    def confirm(self, call: ToolCall, change: Change | None) -> str: ...  # "y" | "a" | "n" | "n:<why>"
    def on_tool_result(self, call: ToolCall, result: str) -> None: ...
    def notice(self, message: str) -> None: ...


class NullUI:
    """Used by tests and as a base: approves nothing interactively."""

    def begin_stream(self): pass
    def on_text(self, chunk): pass
    def on_reasoning(self, chunk): pass
    def end_stream(self, text): pass
    def on_tool_start(self, call, change): pass
    def confirm(self, call, change): return "n:not running interactively (use --yes or a mode)"
    def on_tool_result(self, call, result): pass
    def notice(self, message): pass


def load_instructions(root: Path, limit: int = 6000) -> str:
    for name in INSTRUCTION_FILES:
        f = root / name
        if f.is_file():
            return f"Project instructions from {name}:\n" + truncate(f.read_text("utf-8", "replace"), limit)
    return ""


def estimate_tokens(messages: list[dict]) -> int:
    chars = sum(len(m.get("content") or "") + len(json.dumps(m.get("tool_calls", ""))) for m in messages)
    return int(chars / 3.5) + 4 * len(messages)


class Agent:
    def __init__(self, cfg: Config, ws: Workspace, perms: Permissions, ui: UI):
        self.cfg, self.ws, self.perms, self.ui = cfg, ws, perms, ui
        self.native: bool | None = None if cfg.tool_mode == "auto" else cfg.tool_mode == "native"
        self.context_tokens = cfg.context_tokens
        self._checked_server_ctx = False
        self.small_talk: str | None = None
        self.thinking_model = False  # set once the server streams reasoning
        self.messages: list[dict] = [{"role": "system", "content": self.system_prompt()}]

    # ---- prompt ------------------------------------------------------------
    @property
    def text_mode(self) -> bool:
        return self.native is False

    def system_prompt(self) -> str:
        parts = [
            f"You are offpilot, a coding assistant in the user's terminal, working in the project at "
            f"{self.ws.root} on {platform.system()}. You have tools to read, search and edit files and "
            "to run commands.",
            "Rules:\n"
            "- Always reply in the language the user writes in.\n"
            "- Greetings, small talk, questions about yourself: answer in one or two sentences, no tools.\n"
            "- Questions about the code: read what you need, then answer. Do not change anything.\n"
            "- Edit files or run commands ONLY when the user asks for a change or an action (fix, add, "
            "write, refactor, run…). If you notice a bug they did not ask about, mention it and ask.\n"
            "- Before a tool call, say in one short sentence what you are about to do.\n"
            "- Read a file before editing it; prefer edit_file for small changes; keep changes minimal; "
            "run the tests when relevant; use paths relative to the project root; never invent file "
            "contents.\n"
            "- When the task is done, reply with a short summary and no tool call.",
            COPY_HINT,
        ]
        if self.text_mode:
            parts.append(
                "Tools:\n" + text_protocol_doc() + "\n\nTo call a tool, reply with only this block "
                "(one call per reply) and wait for the result:\n<tool>\n"
                '{"name": "read_file", "arguments": {"path": "README.md"}}\n</tool>\n'
                "Arguments are JSON; escape newlines and quotes in strings. "
                "When no tool is needed, answer normally.")
        if instr := load_instructions(self.ws.root):
            parts.append(instr)
        return "\n\n".join(parts)

    def reset(self) -> None:
        self.messages = [{"role": "system", "content": self.system_prompt()}]

    # ---- turn loop ---------------------------------------------------------
    def run(self, user_text: str) -> str:
        self.messages.append({"role": "user", "content": user_text})
        self.small_talk = small_talk_language(user_text)
        seen: dict[str, int] = {}
        empty = server_parse_errors = 0
        try:
            for _ in range(self.cfg.max_steps):
                self.maybe_compact()
                try:
                    text, calls = self.generate()
                except client.ModelError as e:
                    # Ollama aborts with "EOF" when a Qwen model writes its own tool-call tag in a
                    # form Ollama cannot parse (e.g. while quoting code). Ask once for a clean reply.
                    if "EOF" not in str(e):
                        raise
                    server_parse_errors += 1
                    partial = getattr(e, "partial", "")
                    if server_parse_errors > 1:
                        self.ui.end_stream(partial)
                        self.ui.notice("the server cut the reply off again: Ollama fails when a Qwen model "
                                       "writes its own tool-call tag in an answer. Ask it to avoid quoting "
                                       "that tag, or use another model.")
                        self.messages.append({"role": "assistant", "content": partial or "(no reply)"})
                        return partial
                    self.ui.notice("the server could not parse the model's reply; asking it to answer again")
                    self.messages.append({"role": "user", "content": PARSE_NUDGE})
                    continue
                if not calls and not text.strip():
                    # thinking models sometimes end a turn with reasoning only: nudge once, then give up
                    empty += 1
                    if empty == 1:
                        self.messages.append({"role": "user", "content": NUDGE})
                        continue
                    self.ui.notice("the model returned an empty reply twice; try rephrasing, /compact, "
                                   "or --think none")
                    return ""
                if not calls:
                    self.messages.append({"role": "assistant", "content": text})
                    return text
                self._record_calls(text, calls)
                for call in calls:
                    key = call.name + json.dumps(call.args, sort_keys=True)
                    seen[key] = seen.get(key, 0) + 1
                    if seen[key] >= 3:
                        result = ("Error: you already made this exact call twice in this task. "
                                  "Use the earlier result or try a different approach.")
                    else:
                        result = self.execute(call)
                    self._record_result(call, result)
            self.ui.notice(f"stopped after {self.cfg.max_steps} tool steps (max_steps); say 'continue' to go on")
            return ""
        except KeyboardInterrupt:
            self._repair()
            raise

    def generate(self) -> tuple[str, list[ToolCall]]:
        tools = openai_tools() if not self.text_mode and not self.small_talk else None
        try:
            text, acc = self._stream(tools)
        except client.ToolsUnsupported:
            self.native = False
            self.messages[0]["content"] = self.system_prompt()
            self.ui.notice("this model/server has no native tool calling; using offpilot's text protocol")
            text, acc = self._stream(None)
        calls = from_native(acc)
        clean = strip_think(text)
        if calls:
            if self.native is None:
                self.native = True
        else:
            calls, clean = parse_text(clean, TOOL_NAMES)
            if self.small_talk:
                calls = []  # chit-chat never runs tools, even ones the model printed
        self.ui.end_stream(clean)
        if self.last_finish == "length" and not calls:
            self.ui.notice("the reply was cut off by the server's token limit (finish_reason=length)")
        self._check_server_context()
        return clean if not self.text_mode else strip_think(text), calls

    def _request_messages(self) -> list[dict]:
        if not self.small_talk:
            return self.messages
        hint = (f"The user is making small talk in {self.small_talk}. Reply with one short friendly sentence "
                f"in {self.small_talk}, offer help with their code, and call no tools.")
        return [*self.messages, {"role": "system", "content": hint}]

    def _stream(self, tools):
        text, acc = "", {}
        self.last_finish = ""
        self.ui.begin_stream()
        try:
            for kind, value in client.stream_chat(
                self.cfg.base_url, self.cfg.api_key, self.cfg.model, self._request_messages(), tools,
                self.cfg.temperature, self.cfg.request_timeout,
                "none" if self.small_talk and self.thinking_model else self.cfg.reasoning,
            ):
                if kind == "text":
                    text += value
                    self.ui.on_text(value)
                elif kind == "reasoning":
                    self.thinking_model = True
                    self.ui.on_reasoning(value)
                elif kind == "tool_calls":
                    merge_deltas(acc, value)
                elif kind == "finish":
                    self.last_finish = str(value)
        except OSError as e:  # connection dropped / timeout mid-stream
            raise client.ModelError(f"connection to the model was lost: {e}") from None
        except client.ModelError as e:
            e.partial = strip_think(text)  # what streamed before the failure
            raise
        return text, acc

    def _record_calls(self, text: str, calls: list[ToolCall]) -> None:
        if self.text_mode:
            self.messages.append({"role": "assistant", "content": text})
            return
        self.messages.append({
            "role": "assistant", "content": text or None,
            "tool_calls": [{"id": c.id, "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.args)}} for c in calls],
        })

    def _record_result(self, call: ToolCall, result: str) -> None:
        if self.text_mode:
            self.messages.append({"role": "user",
                                  "content": f"<tool_result name=\"{call.name}\">\n{result}\n</tool_result>"})
        else:
            self.messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

    def _repair(self) -> None:
        """After Ctrl+C: give every dangling native tool call a result so history stays valid."""
        for i in range(len(self.messages) - 1, -1, -1):
            m = self.messages[i]
            if m["role"] == "assistant" and m.get("tool_calls"):
                done = {x.get("tool_call_id") for x in self.messages[i + 1:]}
                for tc in m["tool_calls"]:
                    if tc["id"] not in done:
                        self.messages.append({"role": "tool", "tool_call_id": tc["id"],
                                              "content": "interrupted by the user"})
                break
            if m["role"] == "user":
                break

    # ---- tools -------------------------------------------------------------
    def execute(self, call: ToolCall) -> str:
        if call.error:
            return f"Error: {call.error}. Reply with one valid tool call."
        call.args = client.unescape(call.args)
        if call.name not in TOOL_NAMES:
            return f"Error: unknown tool {call.name!r}. Available: {', '.join(sorted(TOOL_NAMES))}"
        decision = self.perms.decide(call.name, call.args)
        if decision.startswith("deny"):
            return "Error: " + decision.split(":", 1)[1].strip()
        change = None
        if call.name in WRITE_TOOLS:
            try:
                change = self.ws.prepare(call.name, call.args)
            except ToolError as e:
                result = f"Error: {e}"
                self.ui.on_tool_result(call, result)
                return result
            if change.old == change.new:
                return "No change: the new content is identical to the current file."
        self.ui.on_tool_start(call, change)
        if decision == "ask":
            answer = self.ui.confirm(call, change)
            if answer.startswith("n"):
                why = answer[2:].strip() if ":" in answer else ""
                result = "The user declined this action." + (f" They said: {why}" if why else "")
                self.ui.on_tool_result(call, result)
                return result
            if answer == "a":
                self.perms.remember(call.name, call.args)
        result = self.ws.apply(change) if change else self.ws.run_tool(call.name, call.args)
        self.ui.on_tool_result(call, result)
        return truncate(result, self.cfg.max_tool_output)

    # ---- context management ------------------------------------------------
    def tokens(self) -> int:
        return estimate_tokens(self.messages) + (0 if self.text_mode else 700)

    def maybe_compact(self) -> None:
        budget = int(self.context_tokens * 0.7)
        if self.tokens() <= budget:
            return
        self.shrink_tool_results(keep_last=4)
        if self.tokens() > budget:
            self.compact()

    def shrink_tool_results(self, keep_last: int) -> None:
        for m in self.messages[1:-keep_last or None]:
            content = m.get("content") or ""
            is_result = m["role"] == "tool" or content.startswith("<tool_result")
            if is_result and len(content) > 300:
                first = content.strip().splitlines()[0][:120] if content.strip() else ""
                stub = f"[old tool output removed to save context; it began: {first}]"
                m["content"] = (f"<tool_result>\n{stub}\n</tool_result>" if m["role"] == "user" else stub)

    def compact(self) -> bool:
        """Summarise everything before the current request into one message."""
        cut = self._last_user_index()
        if cut <= 1:
            return False
        old = self.messages[1:cut]
        transcript = "\n\n".join(_render(m) for m in old)
        transcript = truncate(transcript, max(4000, int(self.context_tokens * 2.5)))
        self.ui.notice("compacting conversation history…")
        try:
            summary = strip_think(client.complete(
                self.cfg.base_url, self.cfg.api_key, self.cfg.model,
                [{"role": "system", "content": "You summarise coding sessions for another engineer."},
                 {"role": "user", "content": "Summarise this session in under 250 words: the goal, "
                  "files touched and what changed, decisions, and what is still open.\n\n" + transcript}],
                self.cfg.request_timeout))
        except client.ModelError as e:
            self.ui.notice(f"could not summarise ({e}); dropping old messages instead")
            summary = "(earlier messages were dropped to fit the context window)"
        self.messages[1:cut] = [{"role": "user", "content": SUMMARY_PREFIX + summary},
                                {"role": "assistant", "content": "Understood. I will continue from there."}]
        return True

    def _last_user_index(self) -> int:
        for i in range(len(self.messages) - 1, 0, -1):
            m = self.messages[i]
            skip = ("<tool_result", SUMMARY_PREFIX, NUDGE, PARSE_NUDGE)
            if m["role"] == "user" and not (m.get("content") or "").startswith(skip):
                return i
        return len(self.messages)

    def _check_server_context(self) -> None:
        """Ollama silently truncates prompts beyond its window: read the real size once."""
        if self._checked_server_ctx or ":11434" not in self.cfg.base_url:
            return
        self._checked_server_ctx = True
        try:
            import urllib.request
            root = self.cfg.base_url.rsplit("/v1", 1)[0]
            with urllib.request.urlopen(root + "/api/ps", timeout=2) as r:
                models = json.load(r).get("models", [])
            ctx = next((m.get("context_length") for m in models
                        if m.get("name") == self.cfg.model or m.get("model") == self.cfg.model), None)
        except (OSError, ValueError):
            return
        if not ctx:
            return
        smaller = ctx < self.context_tokens
        self.context_tokens = int(ctx)  # the server's real window wins over the configured guess
        if smaller:
            self.ui.notice(f"Ollama runs {self.cfg.model} with a {ctx}-token window; offpilot will stay "
                           "inside it. For better results restart Ollama with OLLAMA_CONTEXT_LENGTH=16384.")


def _render(m: dict) -> str:
    content = m.get("content") or ""
    if m.get("tool_calls"):
        content += " " + " ".join(f"[{t['function']['name']}({t['function']['arguments'][:200]})]"
                                  for t in m["tool_calls"])
    return f"{m['role']}: {truncate(content, 1500)}"

"""Tool-call extraction: native streamed deltas and a forgiving text protocol.

Small local models often print a tool call instead of emitting a native one. We accept:
  <tool>{"name": "...", "arguments": {...}}</tool>                    (offpilot's text protocol)
  <tool_call>{"name": "...", "arguments": {...}}</tool_call>          (Hermes / Qwen 2.5)
  <tool_call><function=NAME><parameter=KEY>value</parameter></function></tool_call>  (Qwen3-Coder)
  ```json {"name": "...", "arguments": {...}} ```                       (fenced JSON)
  {"name": "...", "arguments": {...}}                                  (bare JSON in the reply)
Only names of real tools are accepted, so ordinary JSON in an answer is left alone.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

_DECODER = json.JSONDecoder(strict=False)  # strict=False: raw newlines inside strings are fine
_TAG = re.compile(r"<(tool_call|tool_use|function_call|tool)>(.*?)(?:</\1>|$)", re.S)
_FENCE = re.compile(r"```(?:json|tool_call|tool)?\s*\n(.*?)```", re.S)
_QWEN_FN = re.compile(r"<function=([\w.-]+)>(.*?)(?:</function>|$)", re.S)
_QWEN_PARAM = re.compile(r"<parameter=([\w.-]+)>(.*?)</parameter>", re.S)
_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.S)


@dataclass
class ToolCall:
    name: str
    args: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: "call_" + uuid.uuid4().hex[:12])
    error: str | None = None  # set when the call could not be parsed


def strip_think(text: str) -> str:
    return _THINK.sub("", text).strip()


def merge_deltas(acc: dict[int, dict], deltas: list[dict]) -> None:
    """Accumulate OpenAI streaming tool_call fragments, keyed by index."""
    for d in deltas:
        slot = acc.setdefault(d.get("index", len(acc)), {"id": "", "name": "", "arguments": ""})
        slot["id"] = d.get("id") or slot["id"]
        fn = d.get("function") or {}
        slot["name"] += fn.get("name") or ""
        args = fn.get("arguments")
        if isinstance(args, dict):  # some servers send a finished object
            slot["arguments"] = json.dumps(args)
        elif args:
            slot["arguments"] += args


def from_native(acc: dict[int, dict]) -> list[ToolCall]:
    calls = []
    for slot in (acc[i] for i in sorted(acc)):
        call = ToolCall(name=slot["name"].strip(), id=slot["id"] or ToolCall("").id)
        try:
            args = _loads(slot["arguments"] or "{}")
            call.args = args if isinstance(args, dict) else {}
        except ValueError as e:
            call.error = f"arguments are not valid JSON ({e})"
        calls.append(call)
    return calls


def _loads(text: str):
    text = text.strip()
    try:
        return _DECODER.decode(text)
    except ValueError:
        # common small-model slip: trailing commas
        return _DECODER.decode(re.sub(r",\s*([}\]])", r"\1", text))


def _normalize(obj, names: set[str]) -> ToolCall | None:
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("function"), dict):  # {"function": {"name", "arguments"}}
        obj = obj["function"]
    name = obj.get("name") or obj.get("tool") or obj.get("tool_name")
    if name not in names:
        return None
    args = obj.get("arguments", obj.get("parameters", obj.get("args", obj.get("input", {}))))
    if isinstance(args, str):
        try:
            args = _loads(args)
        except ValueError:
            return ToolCall(name=name, error="arguments are not valid JSON")
    if not isinstance(args, dict):
        return ToolCall(name=name, error="arguments must be a JSON object")
    return ToolCall(name=name, args=args)


def _strip_one_newline(s: str) -> str:
    s = s[1:] if s.startswith("\n") else s
    return s[:-1] if s.endswith("\n") else s


def _parse_block(body: str, names: set[str]) -> ToolCall | None:
    body = body.strip()
    fn = _QWEN_FN.search(body)
    if fn:
        name = fn.group(1)
        args = {k: _strip_one_newline(v) for k, v in _QWEN_PARAM.findall(fn.group(2))}
        if name not in names:
            return ToolCall(name=name, error=f"unknown tool {name!r}")
        return ToolCall(name=name, args=args)
    try:
        obj = _loads(body)
    except ValueError as e:
        return ToolCall(name="?", error=f"could not parse tool call JSON ({e})")
    call = _normalize(obj, names)
    if call is None and isinstance(obj, dict):
        return ToolCall(name=str(obj.get("name", "?")), error="unknown tool or missing 'name'")
    return call


def _bare_json(text: str, names: set[str]) -> tuple[list[ToolCall], list[tuple[int, int]]]:
    calls, spans, i = [], [], 0
    while (i := text.find("{", i)) != -1:
        try:
            obj, end = _DECODER.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        call = _normalize(obj, names)
        if call:
            calls.append(call)
            spans.append((i, end))
            i = end
        else:
            i += 1
    return calls, spans


def parse_text(text: str, names: set[str]) -> tuple[list[ToolCall], str]:
    """Find tool calls written as text. Returns (calls, text with the calls removed)."""
    calls: list[ToolCall] = []
    for m in _TAG.finditer(text):
        if (call := _parse_block(m.group(2), names)) is not None:
            calls.append(call)
    if calls or "<tool_call>" in text or "<tool>" in text:
        return calls, _TAG.sub("", text).strip()
    if _QWEN_FN.search(text):  # <function=...> without the outer tag
        call = _parse_block(text[text.index("<function="):], names)
        return ([call] if call else []), _QWEN_FN.sub("", text).strip()
    for m in _FENCE.finditer(text):
        try:
            call = _normalize(_loads(m.group(1)), names)
        except ValueError:
            continue
        if call:
            calls.append(call)
    if calls:
        return calls, _FENCE.sub(lambda m: "" if _is_call(m.group(1), names) else m.group(0), text).strip()
    calls, spans = _bare_json(text, names)
    for start, end in reversed(spans):
        text = text[:start] + text[end:]
    return calls, text.strip()


def _is_call(body: str, names: set[str]) -> bool:
    try:
        return _normalize(_loads(body), names) is not None
    except ValueError:
        return False

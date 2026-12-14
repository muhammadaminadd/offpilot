"""Minimal OpenAI-compatible client (stdlib only): streaming chat + model listing + discovery."""

from __future__ import annotations

import contextlib
import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from urllib.parse import urlparse

# Default ports of popular local servers, probed in this order.
KNOWN_SERVERS = [
    ("Ollama", "http://localhost:11434/v1"),
    ("LM Studio", "http://localhost:1234/v1"),
    ("llama.cpp", "http://localhost:8080/v1"),
    ("vLLM", "http://localhost:8000/v1"),
]


# Ollama's Qwen tool-call parser fails with HTTP 500 "EOF" when "<tool_call" appears in ANY message
# (a file the model read, the user's prompt...). We send it with a zero-width space and undo that
# in tool arguments (see unescape).
TRAP, ESCAPED = "<tool_call", "<\u200btool_call"


def escape_messages(messages: list[dict]) -> list[dict]:
    return [{**m, "content": m["content"].replace(TRAP, ESCAPED)}
            if isinstance(m.get("content"), str) and TRAP in m["content"] else m for m in messages]


def unescape(value):
    if isinstance(value, str):
        return value.replace(ESCAPED, TRAP)
    if isinstance(value, dict):
        return {k: unescape(v) for k, v in value.items()}
    return value


class ModelError(Exception):
    """The endpoint answered with an error or could not be reached."""


class ToolsUnsupported(ModelError):
    """The server rejected the `tools` parameter: switch to the text protocol."""


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if "://" not in url:
        url = "http://" + url
    if urlparse(url).path in ("", "/"):
        url += "/v1"
    return url


def _request(url: str, api_key: str, body: dict | None = None, timeout: float = 30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {api_key or 'local'}")
    return urllib.request.urlopen(req, timeout=timeout)


def list_models(base_url: str, api_key: str = "", timeout: float = 5) -> list[str]:
    try:
        with _request(base_url + "/models", api_key, timeout=timeout) as resp:
            data = json.load(resp)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ModelError(f"cannot list models at {base_url}: {e}") from None
    return sorted(m["id"] for m in data.get("data", []) if "id" in m)


def discover(timeout: float = 0.6) -> list[tuple[str, str, list[str]]]:
    """Return [(server name, base_url, models)] for every local server that answers."""
    found = []
    for name, url in KNOWN_SERVERS:
        with contextlib.suppress(ModelError):
            found.append((name, url, list_models(url, timeout=timeout)))
    return found


def stream_chat(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    tools: list[dict] | None,
    temperature: float,
    timeout: float,
    reasoning: str = "",
) -> Iterator[tuple[str, object]]:
    """Yield ("text", str) | ("reasoning", str) | ("tool_calls", list) | ("finish", str)."""
    body: dict = {"model": model, "messages": escape_messages(messages), "stream": True, "temperature": temperature}
    if tools:
        body["tools"] = tools
    if reasoning:  # thinking models: none | low | medium | high
        body["reasoning_effort"] = reasoning
    try:
        resp = _request(base_url + "/chat/completions", api_key, body, timeout)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        if tools and e.code in (400, 404, 422, 500) and "tool" in detail.lower():
            raise ToolsUnsupported(detail) from None
        raise ModelError(f"HTTP {e.code} from {base_url}: {detail}") from None
    except (urllib.error.URLError, OSError) as e:
        raise ModelError(f"cannot reach {base_url}: {e}") from None
    with resp:
        for raw in resp:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                chunk = json.loads(payload)
            except ValueError:
                continue
            if "error" in chunk:
                raise ModelError(str(chunk["error"]))
            for choice in chunk.get("choices", [])[:1]:
                delta = choice.get("delta") or {}
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if reasoning:
                    yield "reasoning", reasoning
                if delta.get("content"):
                    yield "text", delta["content"]
                if delta.get("tool_calls"):
                    yield "tool_calls", delta["tool_calls"]
                if choice.get("finish_reason"):
                    yield "finish", choice["finish_reason"]


def complete(base_url: str, api_key: str, model: str, messages: list[dict], timeout: float) -> str:
    """Non-tool helper used for summaries."""
    return "".join(
        v for k, v in stream_chat(base_url, api_key, model, messages, None, 0.1, timeout) if k == "text"
    )

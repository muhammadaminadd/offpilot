"""A fake OpenAI-compatible server so tests never need a real model."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class FakeModel:
    """Replies are consumed in order. Each reply is a dict:
    {"text": "..."}                       streamed content
    {"reasoning": "..."}                  streamed thinking (delta.reasoning, empty content)
    {"tool_calls": [(name, args_dict)]}   native tool calls (arguments streamed in fragments)
    {"status": 400, "error": "..."}       HTTP error
    """

    def __init__(self):
        self.replies: list[dict] = []
        self.requests: list[dict] = []
        self.models = ["qwen2.5-coder:7b", "nomic-embed-text"]

    def script(self, *replies: dict) -> FakeModel:
        self.replies.extend(replies)
        return self


def _handler(model: FakeModel):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/v1/models":
                self._json(200, {"data": [{"id": m} for m in model.models]})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            model.requests.append(req)
            reply = model.replies.pop(0) if model.replies else {"text": "(script exhausted)"}
            if "status" in reply:
                return self._json(reply["status"], {"error": {"message": reply["error"]}})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def send(delta, finish=None):
                chunk = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())

            for i in range(0, len(reply.get("reasoning", "")), 9):  # Ollama: delta.reasoning
                send({"content": "", "reasoning": reply["reasoning"][i:i + 9]})
            text = reply.get("text", "")
            for i in range(0, len(text), 7):
                send({"content": text[i:i + 7]})
            for idx, (name, args) in enumerate(reply.get("tool_calls", [])):
                raw = json.dumps(args)
                send({"tool_calls": [{"index": idx, "id": f"call_{idx}", "type": "function",
                                      "function": {"name": name, "arguments": raw[:5]}}]})
                send({"tool_calls": [{"index": idx, "function": {"arguments": raw[5:]}}]})
            send({}, "tool_calls" if reply.get("tool_calls") else "stop")
            self.wfile.write(b"data: [DONE]\n\n")

    return H


@pytest.fixture
def fake_model():
    model = FakeModel()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(model))
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    model.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    yield model
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def isolated_config(tmp_path_factory, monkeypatch):
    """Never read or write the developer's real config."""
    home = tmp_path_factory.mktemp("cfg")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("APPDATA", str(home))
    for var in ("OFFPILOT_BASE_URL", "OFFPILOT_MODEL", "OFFPILOT_API_KEY", "OFFPILOT_TOOL_MODE", "OFFPILOT_CONTEXT",
                "OFFPILOT_MODE", "OFFPILOT_NO_CLEAR", "OFFPILOT_AGENT"):
        monkeypatch.delenv(var, raising=False)

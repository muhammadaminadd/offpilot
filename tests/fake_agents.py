"""Fake agent CLIs for tests: `fake_agents.py acp [--no-auth]` speaks ACP, `fake_agents.py claude` speaks
Claude Code stream-json. What they do depends on the prompt text: hello / edit / slow."""

import json
import sys
from pathlib import Path


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def lines():
    for line in sys.stdin:
        if line.strip():
            yield json.loads(line)


def acp(no_auth: bool):
    msgs = lines()
    sid = "s1"
    next_id = 100

    def update(u):
        out({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": u}})

    def chunk(text, kind="agent_message_chunk"):
        update({"sessionUpdate": kind, "content": {"type": "text", "text": text}})

    for m in msgs:
        method, rid, params = m.get("method"), m.get("id"), m.get("params") or {}
        if method == "initialize":
            out({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {},
                                                         "authMethods": [{"id": "x", "name": "X"}]}})
        elif method == "session/new":
            if no_auth:
                out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "Authentication required"}})
            else:
                out({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": sid}})
        elif method == "session/prompt":
            text = params["prompt"][0]["text"]
            if text.startswith("(offpilot: "):  # the <copy> hint on the first message
                text = text.split("\n\n", 1)[1]
            if text == "hello":
                chunk("user greets", "agent_thought_chunk")
                chunk("Hel")
                chunk("lo!")
                out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
            elif text.startswith("edit") or text.startswith("I declined"):
                if text.startswith("I declined"):
                    chunk("ok: " + text)
                    out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
                    continue
                chunk("Fixing.")
                diff = {"type": "diff", "path": "calc.py", "oldText": "return a - b\n", "newText": "return a + b\n"}
                tc = {"toolCallId": "t1", "title": "Edit calc.py", "kind": "edit", "status": "pending",
                      "content": [diff]}
                update({"sessionUpdate": "tool_call", **tc})
                next_id += 1
                out({"jsonrpc": "2.0", "id": next_id, "method": "session/request_permission", "params": {
                    "sessionId": sid, "toolCall": tc, "options": [
                        {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "always", "name": "Always", "kind": "allow_always"},
                        {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}})
                answer = next(msgs)
                outcome = answer["result"]["outcome"]
                picked = outcome.get("optionId", outcome["outcome"])
                if picked in ("yes", "always"):
                    Path("calc.py").write_text("return a + b\n")
                update({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed",
                        "content": [{"type": "content", "content": {"type": "text", "text": f"picked {picked}"}}]})
                chunk(f"done {picked}")
                out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
            elif text == "slow":
                chunk("working")
                for m2 in msgs:
                    if m2.get("method") == "session/cancel":
                        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "cancelled"}})
                        break
        elif rid is not None:
            out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "nope"}})


def claude():
    msgs = lines()

    def delta(kind, key, text):
        out({"type": "stream_event", "parent_tool_use_id": None,
             "event": {"type": "content_block_delta", "delta": {"type": kind, key: text}}})

    def result(**kw):
        out({"type": "result", "subtype": "success", "is_error": False, "result": "", **kw})

    for m in msgs:
        if m.get("type") == "control_request":
            out({"type": "control_response", "response": {"subtype": "success", "request_id": m["request_id"]}})
            continue
        text = m["message"]["content"]
        if text == "hello":
            delta("thinking_delta", "thinking", "user greets")
            delta("text_delta", "text", "Hel")
            delta("text_delta", "text", "lo!")
            result()
        elif text == "login":
            out({"type": "result", "subtype": "success", "is_error": True,
                 "result": "Not logged in · Please run /login"})
        elif text == "edit":
            delta("text_delta", "text", "Fixing.")
            inp = {"file_path": str(Path("calc.py").resolve()), "old_string": "a - b", "new_string": "a + b"}
            out({"type": "assistant", "parent_tool_use_id": None,
                 "message": {"content": [{"type": "tool_use", "id": "tu1", "name": "Edit", "input": inp}]}})
            out({"type": "control_request", "request_id": "r1", "request": {
                "subtype": "can_use_tool", "tool_name": "Edit", "input": inp, "tool_use_id": "tu1"}})
            resp = next(msgs)["response"]["response"]
            if resp["behavior"] == "allow":
                p = Path("calc.py")
                p.write_text(p.read_text().replace("a - b", "a + b"))
                res = {"type": "tool_result", "tool_use_id": "tu1", "content": "updated"}
            else:
                res = {"type": "tool_result", "tool_use_id": "tu1", "content": resp["message"], "is_error": True}
            out({"type": "user", "parent_tool_use_id": None, "message": {"role": "user", "content": [res]}})
            delta("text_delta", "text", "done " + resp["behavior"])
            result()
        elif text == "slow":
            delta("text_delta", "text", "working")
            for m2 in msgs:
                if m2.get("type") == "control_request" and m2["request"]["subtype"] == "interrupt":
                    out({"type": "control_response", "response": {"subtype": "success",
                                                                  "request_id": m2["request_id"]}})
                    result(subtype="error_during_execution")  # what an interrupted turn ends with
                    break


if __name__ == "__main__":
    acp("--no-auth" in sys.argv) if sys.argv[1] == "acp" else claude()

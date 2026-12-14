import json

import pytest

from offpilot import cli, config
from offpilot.agent import Agent, NullUI
from offpilot.permissions import Permissions
from offpilot.tools import Workspace


class RecordingUI(NullUI):
    def __init__(self, answer="y"):
        self.answer, self.asked, self.notices, self.results = answer, [], [], []

    def confirm(self, call, change):
        self.asked.append(call.name)
        return self.answer

    def notice(self, message):
        self.notices.append(message)

    def on_tool_result(self, call, result):
        self.results.append(result)


def make_agent(fake_model, tmp_path, mode="ask", ui=None, **cfg_kw):
    cfg = config.Config(base_url=fake_model.base_url, model="qwen2.5-coder:7b", **cfg_kw)
    ui = ui or RecordingUI()
    return Agent(cfg, Workspace(tmp_path), Permissions(mode), ui), ui


def test_native_tool_loop_writes_file(fake_model, tmp_path):
    fake_model.script(
        {"tool_calls": [("write_file", {"path": "hello.py", "content": "print('hi')\n"})]},
        {"text": "Created hello.py."},
    )
    agent, ui = make_agent(fake_model, tmp_path)
    assert agent.run("make hello.py") == "Created hello.py."
    assert (tmp_path / "hello.py").read_text() == "print('hi')\n"
    assert ui.asked == ["write_file"]
    first, second = fake_model.requests
    assert first["tools"] and first["stream"] is True
    assert second["messages"][-1]["role"] == "tool"
    assert second["messages"][-2]["tool_calls"][0]["function"]["name"] == "write_file"
    assert agent.native is True


def test_falls_back_to_text_protocol_when_tools_unsupported(fake_model, tmp_path):
    (tmp_path / "a.txt").write_text("alpha\n")
    fake_model.script(
        {"status": 400, "error": "registry.ollama.ai/library/tiny does not support tools"},
        {"text": '<tool_call>\n{"name": "read_file", "arguments": {"path": "a.txt"}}\n</tool_call>'},
        {"text": "The file says alpha."},
    )
    agent, ui = make_agent(fake_model, tmp_path)
    assert agent.run("what is in a.txt?") == "The file says alpha."
    assert agent.text_mode and any("text protocol" in n for n in ui.notices)
    retry, followup = fake_model.requests[1], fake_model.requests[2]
    assert "tools" not in retry and "<tool>" in retry["messages"][0]["content"]
    assert followup["messages"][-1]["role"] == "user"
    assert "1| alpha" in followup["messages"][-1]["content"]


def test_text_call_in_native_mode_is_recorded_as_native(fake_model, tmp_path):
    (tmp_path / "a.txt").write_text("x\n")
    fake_model.script(
        {"text": '```json\n{"name": "read_file", "arguments": {"path": "a.txt"}}\n```'},
        {"text": "done"},
    )
    agent, _ = make_agent(fake_model, tmp_path)
    agent.run("read a.txt")
    msgs = fake_model.requests[1]["messages"]
    assert msgs[-2]["tool_calls"][0]["function"]["name"] == "read_file"
    assert msgs[-1]["role"] == "tool"


def test_declined_edit_is_reported_with_feedback(fake_model, tmp_path):
    fake_model.script({"tool_calls": [("write_file", {"path": "x.py", "content": "1"})]}, {"text": "ok"})
    agent, _ = make_agent(fake_model, tmp_path, ui=RecordingUI("n:use y.py instead"))
    agent.run("write x")
    assert not (tmp_path / "x.py").exists()
    assert "use y.py instead" in fake_model.requests[1]["messages"][-1]["content"]


def test_plan_mode_never_writes_or_runs(fake_model, tmp_path):
    fake_model.script(
        {"tool_calls": [("write_file", {"path": "x.py", "content": "1"}), ("run", {"command": "touch y"})]},
        {"text": "Here is the plan."},
    )
    agent, ui = make_agent(fake_model, tmp_path, mode="plan")
    agent.run("do it")
    assert not (tmp_path / "x.py").exists() and not (tmp_path / "y").exists()
    assert ui.asked == []
    results = [m["content"] for m in fake_model.requests[1]["messages"] if m["role"] == "tool"]
    assert all("plan mode" in r for r in results)


def test_always_answer_skips_later_prompts(fake_model, tmp_path):
    fake_model.script(
        {"tool_calls": [("write_file", {"path": "a", "content": "1"})]},
        {"tool_calls": [("write_file", {"path": "b", "content": "2"})]},
        {"text": "ok"},
    )
    agent, ui = make_agent(fake_model, tmp_path, ui=RecordingUI("a"))
    agent.run("two files")
    assert ui.asked == ["write_file"] and (tmp_path / "b").exists()


def test_repeated_identical_calls_are_stopped(fake_model, tmp_path):
    call = {"tool_calls": [("grep", {"pattern": "nothing"})]}
    fake_model.script(call, call, call, {"text": "giving up"})
    agent, _ = make_agent(fake_model, tmp_path)
    agent.run("find")
    assert "already made this exact call" in fake_model.requests[3]["messages"][-1]["content"]


def test_max_steps(fake_model, tmp_path):
    fake_model.script(*[{"tool_calls": [("list_files", {"pattern": f"*{i}"})]} for i in range(5)])
    agent, ui = make_agent(fake_model, tmp_path, max_steps=3)
    assert agent.run("loop") == ""
    assert any("max_steps" in n for n in ui.notices)


def test_compaction_summarises_old_turns(fake_model, tmp_path):
    agent, ui = make_agent(fake_model, tmp_path, context_tokens=600)
    fake_model.script({"text": "first answer " * 60}, {"text": "SUMMARY: user asked twice"}, {"text": "third"})
    agent.run("first question " * 20)
    agent.run("second question")
    summary_req = fake_model.requests[1]
    assert "tools" not in summary_req and "Summarise" in summary_req["messages"][1]["content"]
    contents = [m["content"] for m in agent.messages]
    assert any("SUMMARY: user asked twice" in c for c in contents)
    assert not any(c.startswith("first question") for c in contents)
    assert agent.messages[-2]["content"] == "second question"


def test_ctrl_c_leaves_valid_history(fake_model, tmp_path):
    class InterruptUI(RecordingUI):
        def confirm(self, call, change):
            raise KeyboardInterrupt

    fake_model.script({"tool_calls": [("run", {"command": "echo hi"})]})
    agent, _ = make_agent(fake_model, tmp_path, ui=InterruptUI())
    with pytest.raises(KeyboardInterrupt):
        agent.run("go")
    assert agent.messages[-1] == {"role": "tool", "tool_call_id": "call_0", "content": "interrupted by the user"}


def test_project_instructions_in_system_prompt(fake_model, tmp_path):
    (tmp_path / "AGENTS.md").write_text("Always use tabs.")
    agent, _ = make_agent(fake_model, tmp_path)
    assert "Always use tabs." in agent.messages[0]["content"]


def test_config_file_and_env(tmp_path, monkeypatch):
    f = tmp_path / "c.toml"
    f.write_text('model = "a"\ncontext_tokens = 4096\nallow_commands = ["pytest*"]\n')
    monkeypatch.setenv("OFFPILOT_MODEL", "b")
    cfg = config.load(f)
    assert (cfg.model, cfg.context_tokens, cfg.allow_commands) == ("b", 4096, ["pytest*"])
    f.write_text("bogus = 1\n")
    with pytest.raises(SystemExit):
        config.load(f)


def test_save_choice_keeps_other_keys():
    path = config.save_choice("model", "x")
    path.write_text(path.read_text() + "mode = \"plan\"\n")
    config.save_choice("model", "y")
    cfg = config.load()
    assert (cfg.model, cfg.mode) == ("y", "plan")


def test_cli_oneshot_and_list_models(fake_model, tmp_path, capsys):
    fake_model.script({"tool_calls": [("list_files", {})]}, {"text": "There is one file."})
    (tmp_path / "only.txt").write_text("")
    cli.main(["--base-url", fake_model.base_url, "-C", str(tmp_path), "-p", "what files?"])
    assert "There is one file." in capsys.readouterr().out
    cli.main(["--base-url", fake_model.base_url, "--list-models"])
    assert capsys.readouterr().out.split() == ["qwen2.5-coder:7b"]  # embedding model hidden
    req = fake_model.requests[0]
    assert req["model"] == "qwen2.5-coder:7b" and json.dumps(req["messages"]).count("what files?") == 1


def test_cli_oneshot_refuses_writes_without_yes(fake_model, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    fake_model.script({"tool_calls": [("write_file", {"path": "x", "content": "1"})]}, {"text": "could not"})
    cli.main(["--base-url", fake_model.base_url, "-C", str(tmp_path), "-p", "write x"])
    assert not (tmp_path / "x").exists()
    assert "--yes" in fake_model.requests[1]["messages"][-1]["content"]


def test_cli_unreachable_server_exits_cleanly(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--base-url", "http://127.0.0.1:9/v1", "-p", "hi"])
    assert e.value.code == 1


def test_reasoning_is_shown_but_never_sent_back(fake_model, tmp_path):
    class ThinkUI(RecordingUI):
        thought = ""

        def on_reasoning(self, chunk):
            self.thought += chunk

    fake_model.script(
        {"reasoning": "The user wants a file list. SECRET-THOUGHT", "tool_calls": [("list_files", {})]},
        {"reasoning": "Now answer.", "text": "No files."},
    )
    agent, ui = make_agent(fake_model, tmp_path, ui=ThinkUI(), reasoning="low")
    assert agent.run("files?") == "No files."
    assert "SECRET-THOUGHT" in ui.thought
    assert "SECRET-THOUGHT" not in json.dumps(fake_model.requests[1]["messages"])
    assert fake_model.requests[0]["reasoning_effort"] == "low"


def test_reasoning_only_reply_is_nudged_then_continues(fake_model, tmp_path):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    fake_model.script(
        {"tool_calls": [("read_file", {"path": "calc.py"})]},
        {"reasoning": "I should fix it..."},  # thinking only: no content, no tool call
        {"tool_calls": [("edit_file", {"path": "calc.py", "old_text": "a - b", "new_text": "a + b"})]},
        {"text": "Fixed."},
    )
    agent, ui = make_agent(fake_model, tmp_path, mode="auto-edit")
    assert agent.run("fix calc.py") == "Fixed."
    assert "a + b" in (tmp_path / "calc.py").read_text()
    assert fake_model.requests[2]["messages"][-1]["content"].startswith("(offpilot: your last reply was empty")


def test_two_empty_replies_stop_with_a_clear_message(fake_model, tmp_path):
    fake_model.script({"reasoning": "hmm"}, {"text": ""})
    agent, ui = make_agent(fake_model, tmp_path)
    assert agent.run("do something") == ""
    assert any("empty reply" in n for n in ui.notices)
    assert agent._last_user_index() == 1  # the nudge is not mistaken for the user's request


def test_tool_call_tag_never_reaches_the_server_raw(fake_model, tmp_path):
    # Ollama + Qwen returns HTTP 500 "EOF" if "<tool_call" appears in any message
    (tmp_path / "parser.py").write_text('TAG = "<tool_call>"\n')
    fake_model.script(
        {"tool_calls": [("read_file", {"path": "parser.py"})]},
        {"tool_calls": [("edit_file", {"path": "parser.py", "old_text": 'TAG = "<​tool_call>"',
                                       "new_text": 'TAG = "<​tool_call> "'})]},
        {"text": "done"},
    )
    agent, _ = make_agent(fake_model, tmp_path, mode="auto-edit")
    agent.run("look at <tool_call> handling")
    for req in fake_model.requests:
        assert "<tool_call" not in json.dumps(req["messages"], ensure_ascii=False)
    assert (tmp_path / "parser.py").read_text() == 'TAG = "<tool_call> "\n'  # escape undone in edits


def test_text_protocol_tag_is_parsed():
    from offpilot.toolcall import parse_text
    from offpilot.tools import TOOL_NAMES
    calls, rest = parse_text('<tool>\n{"name": "grep", "arguments": {"pattern": "x"}}\n</tool>', TOOL_NAMES)
    assert calls[0].name == "grep" and rest == ""


def test_server_parse_error_is_retried_once(fake_model, tmp_path):
    fake_model.script({"status": 500, "error": "EOF"}, {"text": "Clean answer."})
    agent, ui = make_agent(fake_model, tmp_path)
    assert agent.run("explain the parser") == "Clean answer."
    assert "could not parse" in fake_model.requests[1]["messages"][-1]["content"]
    fake_model.script({"status": 500, "error": "EOF"}, {"status": 500, "error": "EOF"})
    assert agent.run("again") == ""
    assert any("cut the reply off" in n for n in ui.notices)
    fake_model.script({"status": 500, "error": "boom"})
    with pytest.raises(Exception, match="boom"):
        agent.run("other error")


@pytest.mark.parametrize("text, lang", [
    ("salom", "Uzbek (Latin script)"), ("Nima gap?", "Uzbek (Latin script)"), ("qalaysan", "Uzbek (Latin script)"),
    ("Salom, qalesan!", "Uzbek (Latin script)"), ("hi", "English"), ("what's up", "English"), ("привет", "Russian"),
    ("salom calc.py ni tuzat", None), ("fix the bug", None), ("ha", None), ("yo'q", None),
    ("testlar o'tadimi?", None), ("", None),
])
def test_small_talk_detection(text, lang):
    from offpilot.agent import small_talk_language
    assert small_talk_language(text) == lang


def test_small_talk_turn_offers_no_tools(fake_model, tmp_path):
    fake_model.script(
        {"text": 'Salom! <tool_call>{"name": "list_files", "arguments": {}}</tool_call>'},
        {"tool_calls": [("list_files", {})]}, {"text": "There is nothing."},
    )
    agent, _ = make_agent(fake_model, tmp_path)
    assert agent.run("nima gap") == "Salom!"  # a printed call is ignored too
    req = fake_model.requests[0]
    assert "tools" not in req and "Uzbek" in req["messages"][-1]["content"]
    assert agent.messages[-2:] == [{"role": "user", "content": "nima gap"},
                                   {"role": "assistant", "content": "Salom!"}]  # hint not stored
    agent.run("list the files")
    assert "tools" in fake_model.requests[1]


def test_small_talk_skips_reasoning_only_on_thinking_models(fake_model, tmp_path):
    fake_model.script({"text": "Hi!"}, {"reasoning": "hmm", "text": "ok"}, {"text": "Hey!"})
    agent, _ = make_agent(fake_model, tmp_path)
    agent.run("hi")
    assert "reasoning_effort" not in fake_model.requests[0]  # unknown server: send nothing extra
    agent.run("what is in this folder")  # server reveals it is a thinking model
    agent.run("thanks")
    assert fake_model.requests[2]["reasoning_effort"] == "none"

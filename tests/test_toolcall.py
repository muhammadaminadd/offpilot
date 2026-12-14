from offpilot.toolcall import from_native, merge_deltas, parse_text, strip_think
from offpilot.tools import TOOL_NAMES

N = TOOL_NAMES


def test_native_fragments_are_merged():
    acc = {}
    merge_deltas(acc, [{"index": 0, "id": "c1", "function": {"name": "read_", "arguments": '{"pa'}}])
    merge_deltas(acc, [{"index": 0, "function": {"name": "file", "arguments": 'th": "a.py"}'}}])
    merge_deltas(acc, [{"index": 1, "id": "c2", "function": {"name": "grep", "arguments": {"pattern": "x"}}}])
    calls = from_native(acc)
    assert [(c.id, c.name, c.args) for c in calls] == [("c1", "read_file", {"path": "a.py"}),
                                                        ("c2", "grep", {"pattern": "x"})]


def test_native_bad_json_reports_error():
    acc = {}
    merge_deltas(acc, [{"index": 0, "function": {"name": "read_file", "arguments": "{oops"}}])
    assert from_native(acc)[0].error


def test_hermes_tag():
    text = 'Let me look.\n<tool_call>\n{"name": "read_file", "arguments": {"path": "x.py"}}\n</tool_call>'
    calls, rest = parse_text(text, N)
    assert calls[0].name == "read_file" and calls[0].args == {"path": "x.py"}
    assert rest == "Let me look."


def test_unclosed_tag_and_raw_newlines_and_trailing_comma():
    text = '<tool_call>{"name": "write_file", "arguments": {"path": "a.txt", "content": "line1\nline2",},}'
    calls, _ = parse_text(text, N)
    assert calls[0].args == {"path": "a.txt", "content": "line1\nline2"}


def test_qwen3_coder_format():
    text = ("<tool_call>\n<function=edit_file>\n<parameter=path>\nsrc/a.py\n</parameter>\n"
            "<parameter=old_text>\n    x = 1\n</parameter>\n<parameter=new_text>\n    x = 2\n</parameter>\n"
            "</function>\n</tool_call>")
    calls, rest = parse_text(text, N)
    assert calls[0].name == "edit_file"
    assert calls[0].args == {"path": "src/a.py", "old_text": "    x = 1", "new_text": "    x = 2"}
    assert rest == ""


def test_fenced_json_and_alternative_keys():
    text = 'I will run tests:\n```json\n{"tool": "run", "parameters": {"command": "pytest"}}\n```\n'
    calls, rest = parse_text(text, N)
    assert (calls[0].name, calls[0].args) == ("run", {"command": "pytest"})
    assert "```" not in rest


def test_bare_json_with_string_arguments():
    text = 'Sure. {"name": "list_files", "arguments": "{\\"pattern\\": \\"*.py\\"}"} done'
    calls, rest = parse_text(text, N)
    assert calls[0].args == {"pattern": "*.py"}
    assert rest == "Sure.  done"


def test_function_wrapper_object():
    calls, _ = parse_text('{"function": {"name": "git", "arguments": {"args": "status"}}}', N)
    assert calls[0].name == "git"


def test_ordinary_json_is_not_a_call():
    text = 'Your config should be:\n```json\n{"name": "my-app", "version": "1.0"}\n```'
    calls, rest = parse_text(text, N)
    assert calls == [] and rest == text


def test_malformed_tag_gives_error_for_the_model():
    calls, _ = parse_text("<tool_call>{name: read_file}</tool_call>", N)
    assert calls[0].error and "parse" in calls[0].error


def test_unknown_tool_in_tag_is_reported():
    calls, _ = parse_text('<tool_call>{"name": "delete_everything", "arguments": {}}</tool_call>', N)
    assert calls[0].error


def test_multiple_tags():
    text = ('<tool_call>{"name": "read_file", "arguments": {"path": "a"}}</tool_call>'
            '<tool_call>{"name": "read_file", "arguments": {"path": "b"}}</tool_call>')
    calls, _ = parse_text(text, N)
    assert [c.args["path"] for c in calls] == ["a", "b"]


def test_strip_think():
    assert strip_think("<think>hmm\nlong</think>\nAnswer") == "Answer"
    assert strip_think("<think>never closed") == ""

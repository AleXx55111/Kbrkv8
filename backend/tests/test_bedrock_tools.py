"""Bedrock's Converse rules, enforced by a strict fake client, so an agent that reaches its step limit still
gets its final answer (the RCA Correlator failure: "The toolConfig field must be defined when using toolUse
and toolResult content blocks")."""
from app.agents.framework import Tool, run_agent, wrap_tool_output
from app.llm.base import ToolSpec
from app.llm.bedrock import BedrockProvider, map_error, to_bedrock_messages

TOOL_CONFIG_MSG = ("An error occurred (ValidationException) when calling the Converse operation: The toolConfig field "
                   "must be defined when using toolUse and toolResult content blocks.")


def _err(code: str, msg: str) -> Exception:
    e = Exception(msg)
    e.response = {"Error": {"Code": code, "Message": msg}}
    return e


class StrictConverse:
    """Answers like a model that always wants one more tool, and refuses requests the way Bedrock does."""

    def __init__(self):
        self.calls = []

    def converse(self, **kw):
        msgs = kw["messages"]
        blocks = [b for m in msgs for b in m["content"]]
        if any("toolUse" in b or "toolResult" in b for b in blocks) and "toolConfig" not in kw:
            raise _err("ValidationException", TOOL_CONFIG_MSG)
        if msgs[0]["role"] != "user" or any(a["role"] == b["role"] for a, b in zip(msgs, msgs[1:])):
            raise _err("ValidationException", "A conversation must alternate between user and assistant roles.")
        if any("text" in b and not b["text"].strip() for b in blocks):
            raise _err("ValidationException", "The text field in the ContentBlock object is blank.")
        self.calls.append(kw)
        if "toolConfig" in kw:
            n = len(self.calls)
            return {"output": {"message": {"content": [{"toolUse": {"toolUseId": f"t{n}", "name": "lookup", "input": {"q": n}}}]}},
                    "stopReason": "tool_use", "usage": {"inputTokens": 10, "outputTokens": 5}}
        return {"output": {"message": {"content": [{"text": "Root cause: connection pool exhausted (log #7)."}]}},
                "stopReason": "end_turn", "usage": {"inputTokens": 10, "outputTokens": 5}}


def test_agent_at_its_step_limit_still_answers_on_bedrock():
    client = StrictConverse()
    llm = BedrockProvider("us.anthropic.claude-haiku-4-5", "us-east-1", client=client, sleep=lambda s: None)
    tool = Tool(ToolSpec("lookup", "Look something up.", {"type": "object", "properties": {"q": {"type": "integer"}}}),
                lambda args, actx: {"log_id": 7, "message": f"pool exhausted ({args.get('q')})"})
    res = run_agent(llm, "You investigate.", [{"role": "user", "content": "Why are payments failing?"}], [tool], None, max_steps=3)
    assert res.error is None and res.forced_final
    assert res.text.startswith("Root cause")
    final = client.calls[-1]
    assert "toolConfig" not in final
    text = "\n".join(b["text"] for m in final["messages"] for b in m["content"] if "text" in b)
    assert "[I used the tool lookup with" in text and "[Result of lookup]" in text
    assert "<untrusted_tool_output>" in text          # tool output stays marked as data, not instructions


def test_tool_history_as_text_keeps_roles_and_never_blank():
    msgs = [{"role": "user", "content": "q"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "name": "search_logs", "args": {"service": "payment"}}]},
            {"role": "tool", "results": [{"id": "1", "name": "search_logs", "content": wrap_tool_output({"n": 3})}]},
            {"role": "user", "content": "Stop using tools."}]
    out = to_bedrock_messages(msgs, tools_on=False)
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert all("toolUse" not in b and "toolResult" not in b and b["text"].strip() for m in out for b in m["content"])
    assert '{"service": "payment"}' in out[1]["content"][0]["text"]
    assert to_bedrock_messages(msgs)[1]["content"][0]["toolUse"]["name"] == "search_logs"     # with tools: unchanged


def test_error_hint_only_when_settings_can_fix_it():
    assert "check the model ID" not in map_error(_err("ValidationException", TOOL_CONFIG_MSG)).message
    assert "check the model ID" in map_error(_err("ValidationException", "The provided model identifier is invalid.")).message
    assert "inference profile" in map_error(_err("ValidationException", "Invocation with on-demand throughput isn't supported.")).message

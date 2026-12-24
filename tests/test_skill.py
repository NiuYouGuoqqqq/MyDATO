import re
from unittest.mock import Mock

import pytest

from data_agent.agent.prompts import BASE_PROMPT, load_skill, parse_skill
from data_agent.agent.runtime import Agent
from data_agent.llm.client import Function, ToolCall, Turn
from data_agent.tools import build_registry


def test_skill_is_injected_once_per_request():
    registry = build_registry()
    body = load_skill()
    names = {item["function"]["name"] for item in registry.schemas()}
    assert set(re.findall(r"`([a-zA-Z_]+)`", body)) == names
    model = Mock()
    call = ToolCall(id="1", function=Function(name="list_tables", arguments="{}"))
    model.chat.side_effect = [Turn(tool_calls=[call]), Turn(content="orders")]
    assert Agent(model, registry).run("有哪些表？") == "orders"
    assert model.chat.call_count == 2
    for i, request in enumerate(model.chat.call_args_list):
        messages, tools = request.args
        assert [m for m in messages if m["role"] == "system"] == [
            {"role": "system", "content": BASE_PROMPT + "\n\n" + body}
        ]
        assert "name: data-analysis" not in messages[0]["content"]
        hidden = {"charts", "calculate", "contribution", "group_share"}
        if i:
            hidden.add("list_tables")
        assert tools == [t for t in registry.schemas() if t["function"]["name"] not in hidden]


@pytest.mark.parametrize("text", [
    "", "---\nname: data-analysis\n", "---\nname: other\n---\nhello",
    "---\nname: data-analysis\n---\n  ",
])
def test_invalid_skill_is_rejected(text):
    with pytest.raises(ValueError):
        parse_skill(text)

import json
from unittest.mock import Mock

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from data_agent.agent.prompts import SYSTEM_PROMPT
from data_agent.agent.runtime import Agent
from data_agent.llm.client import Function, ModelError, ToolCall, Turn
from data_agent.tools import build_registry


def test_clarification_isolation_and_clear():
    model = Mock()
    model.chat.side_effect = [Turn(content=x) for x in ("哪个季度？", "无关", "明白", "新问题")]
    agent = Agent(model, build_registry())
    agent.run("分析营收", thread_id="a")
    agent.run("别的问题", thread_id="b")
    assert len(model.chat.call_args.args[0]) == 2
    agent.run("第一季度", thread_id="a")
    assert [m["content"] for m in model.chat.call_args.args[0]] == [
        SYSTEM_PROMPT, "分析营收", "哪个季度？", "第一季度"]
    agent.memory.clear("a")
    assert not agent.memory.history("a")
    assert len(agent.memory.history("b")) == 2
    agent.run("下一问", thread_id="a")
    assert len(model.chat.call_args.args[0]) == 2


def test_new_budget_and_no_raw_tool_history():
    model = Mock()
    tool = Turn(tool_calls=[ToolCall(id="same", function=Function(name="list_tables", arguments="{}"))])
    model.chat.side_effect = [tool, Turn(content="有订单"), tool, Turn(content="再次查询")]
    agent = Agent(model, build_registry(), max_steps=2, max_calls=1)
    for _ in range(2):
        agent.run("有哪些表", thread_id="a")
    messages = model.chat.call_args_list[2].args[0]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert "tool_calls" not in json.dumps(agent.memory.history("a"))


def test_failed_turn_is_not_replayed():
    model = Mock()
    model.chat.side_effect = [Turn(content="ok"), ModelError("offline"), Turn(content="done")]
    agent = Agent(model, build_registry())
    agent.run("first", thread_id="a")
    with pytest.raises(ModelError):
        agent.run("failed", thread_id="a")
    agent.run("next", thread_id="a")
    assert [m["content"] for m in model.chat.call_args.args[0]][1:] == ["first", "ok", "next"]


@pytest.mark.parametrize(("turns","chars"), [(2, 100), (6, 4)])
def test_bound_complete_exchanges(turns, chars):
    model = Mock()
    model.chat.return_value = Turn(content="A")
    agent = Agent(model, build_registry(), max_history_turns=turns, max_history_chars=chars)
    for q in "1234":
        agent.run(q, thread_id="a")
    messages = model.chat.call_args.args[0]
    assert "问：1" in messages[1]["content"]
    assert [m["content"] for m in messages[2:]] == ["2","A","3","A","4"]
    assert [m["content"] for m in agent.memory.history("a")] == ["3","A","4","A"]


def test_sqlite_reopen_and_delete(tmp_path):
    path = str(tmp_path / "sessions.sqlite")
    model = Mock()
    model.chat.return_value = Turn(content="收到")
    with SqliteSaver.from_conn_string(path) as saver:
        agent = Agent(model, build_registry(), checkpointer=saver)
        agent.run("统计营收", thread_id="test")
    with SqliteSaver.from_conn_string(path) as saver:
        agent = Agent(model, build_registry(), checkpointer=saver)
        agent.run("分区域", thread_id="test")
        assert model.chat.call_args.args[0][1]["content"] == "统计营收"
        agent.memory.clear("test")
    with SqliteSaver.from_conn_string(path) as saver:
        assert Agent(model, build_registry(), checkpointer=saver).memory.history("test") == []

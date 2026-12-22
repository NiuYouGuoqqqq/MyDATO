import json
from unittest.mock import Mock

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from data_agent.agent.planner import needs_plan, parse_plan
from data_agent.agent.runtime import Agent, AgentError
from data_agent.llm.client import Function, ModelError, ToolCall, Turn
from data_agent.query.executor import QueryResult
from data_agent.query.sql_guard import SQLValidationError
from data_agent.tools import build_registry


def plan(*goals):
    fn = Function(name="create_plan", arguments=json.dumps({"tasks": goals}))
    return Turn(tool_calls=[ToolCall(id="plan", function=fn)])


def query(key, task_id, sql="SELECT id FROM orders"):
    fn = Function(name="query_sql", arguments=json.dumps({"task_id": task_id, "sql": sql}))
    return ToolCall(id=key, function=fn)


def scripted(*turns, **options):
    model = Mock()
    model.chat.side_effect = turns
    executor = Mock(return_value=QueryResult(columns=["id"], rows=[{"id": 1}]))
    return Agent(model, build_registry(executor), **options), executor


FIRST = {"description": "查总览"}
SECOND = {"description": "查明细", "depends_on": [1]}
QUESTION = "先查总览再查明细"


def test_routing():
    assert not needs_plan("第一季度营收是多少")
    assert needs_plan("统计营收、订单量和客单价")
    assert needs_plan("对比两个季度")
    assert needs_plan("/plan 查询营收")


@pytest.mark.parametrize("goals", [[], [FIRST, FIRST], [SECOND], [FIRST, {"description": " "}],
                                   [{"description": str(i)} for i in range(6)]])
def test_reject_invalid_plan(goals):
    with pytest.raises(ModelError):
        parse_plan(plan(*goals))


def test_dependencies_and_checkpoint(tmp_path):
    path = str(tmp_path / "test.db")
    with SqliteSaver.from_conn_string(path) as saver:
        agent, executor = scripted(
            plan(FIRST, SECOND),
            Turn(tool_calls=[query("a", 1), query("too_soon", 2)]),
            Turn(tool_calls=[query("duplicate", 1), query("b", 2)]),
            Turn(content="完成"), checkpointer=saver)
        events = []
        assert agent.run(QUESTION, events.append, thread_id="A") == "完成"
        assert executor.call_count == 2
        requests = agent.model.chat.call_args_list
        assert requests[0].args[1][0]["function"]["name"] == "create_plan"
        assert "task_id" in requests[1].args[1][-1]["function"]["parameters"]["required"]
        assert "task_id" not in agent.registry.schemas()[-1]["function"]["parameters"]["properties"]
        assert "依赖任务" in requests[2].args[0][-1]["content"]
        assert any("执行中" in event for event in events)
    with SqliteSaver.from_conn_string(path) as saver:
        agent, _ = scripted(Turn(content="简单回答"), checkpointer=saver)
        tasks = agent.memory.tasks("A")
        assert [t["call_id"] for t in tasks] == ["a", "b"]
        assert all(t["status"] == "completed" for t in tasks)
        assert agent.memory.tasks("B") == []
        agent.run("简单问题", thread_id="A")
        assert agent.memory.tasks("A") == []


def test_failed_then_completed():
    agent, executor = scripted(plan(FIRST), Turn(tool_calls=[query("a", 1)]),
                               Turn(tool_calls=[query("b", 1, "SELECT id FROM orders LIMIT 1")]), Turn(content="完成"))
    executor.side_effect = [SQLValidationError("bad"), executor.return_value]
    trace = []
    agent.run(QUESTION, trace.append, thread_id="A")
    assert any("失败" in event for event in trace)
    assert agent.memory.tasks("A")[0]["call_id"] == "b"


def test_probe_cannot_finish_task():
    agent, executor = scripted(plan(FIRST), Turn(tool_calls=[query("a", 0), query("b", 99)]),
                               Turn(content="提前结束"), Turn(content="仍未查数"))
    with pytest.raises(AgentError, match="计划未完成"):
        agent.run(QUESTION)
    executor.assert_called_once()


def test_clarification_does_not_execute():
    agent, executor = scripted(Turn(content="请确认对比的两个时间段？"))
    assert "请确认" in agent.run(QUESTION)
    executor.assert_not_called()


def test_planning_counts_towards_model_budget():
    agent, executor = scripted(plan(FIRST), Turn(tool_calls=[query("a", 0)]),
                               Turn(tool_calls=[query("b", 1)]), max_steps=3)
    with pytest.raises(AgentError, match="上限"):
        agent.run(QUESTION)
    executor.assert_called_once()

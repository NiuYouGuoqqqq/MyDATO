import json
from unittest.mock import Mock

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from data_agent.agent.runtime import Agent, AgentError
from data_agent.llm.client import Function, ToolCall, Turn
from data_agent.query.executor import QueryResult
from data_agent.query.sql_guard import SQLValidationError
from data_agent.tools import build_registry


def todo(key, *goals):
    fn = Function(name="todoWrite", arguments=json.dumps({"todos": goals}))
    return Turn(tool_calls=[ToolCall(id=key, function=fn)])


def query(key, sql="SELECT id FROM orders"):
    fn = Function(name="query_sql", arguments=json.dumps({"sql": sql}))
    return ToolCall(id=key, function=fn)


def scripted(*turns, **options):
    model = Mock()
    model.chat.side_effect = turns
    executor = Mock(return_value=QueryResult(columns=["id"], rows=[{"id": 1}]))
    return Agent(model, build_registry(executor), **options), executor


FIRST = {"description": "查总览", "status": "in_progress"}
SECOND = {"description": "查明细", "status": "pending", "depends_on": [1]}
DONE = dict(FIRST, status="completed", evidence_ids=["E1"])
QUESTION = "先查总览再查明细"


def test_routing():
    agent, _ = scripted(Turn(content="回答"), Turn(content="请确认范围？"))
    agent.run("第一季度营收是多少")
    agent.run(QUESTION)
    for request in agent.model.chat.call_args_list:
        assert not {"charts", "calculate", "contribution", "group_share"} & {
            t["function"]["name"] for t in request.args[1]}
        assert {"todoWrite", "query_sql"} <= {t["function"]["name"] for t in request.args[1]}


@pytest.mark.parametrize("goals", [[], [FIRST, FIRST], [SECOND], [dict(FIRST, description=" ")],
                                   [dict(FIRST, description=str(i), status="pending") for i in range(17)]])
def test_reject_invalid_todos(goals):
    agent, _ = scripted(todo("start", *goals), Turn(content="请确认范围？"))
    report = agent.run_report(QUESTION)
    assert not report.trace[0]["ok"]
    assert report.tasks == []


def test_dependencies_and_checkpoint(tmp_path):
    path = str(tmp_path / "test.db")
    with SqliteSaver.from_conn_string(path) as saver:
        agent, executor = scripted(
            todo("start", FIRST, SECOND),
            todo("early", dict(FIRST, status="pending"), dict(SECOND, status="in_progress")),
            Turn(tool_calls=[query("a")]),
            todo("progress", DONE, dict(SECOND, status="in_progress")),
            Turn(tool_calls=[query("b", "SELECT id FROM orders LIMIT 1")]),
            todo("end", DONE, dict(SECOND, status="completed", evidence_ids=["E2"])),
            Turn(content="完成"), checkpointer=saver)
        events = []
        assert agent.run(QUESTION, events.append, thread_id="A") == "完成"
        assert executor.call_count == 2
        requests = agent.model.chat.call_args_list
        for i, r in enumerate(requests):
            tools = {t["function"]["name"] for t in r.args[1]}
            assert "todoWrite" in tools
            assert ("charts" in tools) == (i >= 3)
        assert "依赖任务" in requests[2].args[0][-1]["content"]
        assert any("执行中" in event for event in events)
    with SqliteSaver.from_conn_string(path) as saver:
        agent, _ = scripted(Turn(content="简单回答"), checkpointer=saver)
        tasks = agent.memory.tasks("A")
        assert [t["evidence_ids"] for t in tasks] == [["E1"], ["E2"]]
        assert all(t["status"] == "completed" for t in tasks)
        assert agent.memory.tasks("B") == []
        agent.run("简单问题", thread_id="A")
        assert agent.memory.tasks("A") == []


def test_failed_then_completed():
    agent, executor = scripted(
        todo("start", FIRST), Turn(tool_calls=[query("a")]),
        todo("error", dict(FIRST, status="failed", error="SQL 校验失败")),
        Turn(tool_calls=[query("b", "SELECT id FROM orders LIMIT 1")]),
        todo("end", DONE), Turn(content="完成"))
    executor.side_effect = [SQLValidationError("bad"), executor.return_value]
    trace = []
    agent.run(QUESTION, trace.append, thread_id="A")
    assert any("失败" in event for event in trace)
    assert agent.memory.tasks("A")[0]["evidence_ids"] == ["E1"]


def test_query_alone_cannot_finish_task():
    agent, executor = scripted(todo("start", FIRST), Turn(tool_calls=[query("a")]),
                               Turn(content="提前结束"), Turn(content="仍未查数"))
    with pytest.raises(AgentError, match="计划未完成"):
        agent.run(QUESTION)
    executor.assert_called_once()


def test_clarification_does_not_execute():
    agent, executor = scripted(Turn(content="请确认对比的两个时间段？"))
    assert "请确认" in agent.run(QUESTION)
    executor.assert_not_called()


def test_planning_counts_towards_model_budget():
    agent, executor = scripted(todo("start", FIRST), Turn(tool_calls=[query("a")]),
                               Turn(tool_calls=[query("b")]), max_steps=3)
    with pytest.raises(AgentError, match="上限"):
        agent.run(QUESTION)
    executor.assert_called_once()

import json
from unittest.mock import Mock

import pytest
from openai import OpenAI, OpenAIError
from openai.types.chat import ChatCompletion

from data_agent.agent.runtime import Agent, AgentError
from data_agent.llm.client import ChatClient, Function, ModelError, ToolCall, Turn
from data_agent.query.executor import QueryResult
from data_agent.query.sql_guard import SQLValidationError
from data_agent.tools import build_registry


def call(key, name="list_tables", **args):
    return ToolCall(id=key, function=Function(name=name, arguments=json.dumps(args)))


def completion(turn, reason):
    return ChatCompletion.model_validate({
        "id": "test", "object": "chat.completion", "created": 1, "model": "test",
        "choices": [{"index": 0, "finish_reason": reason, "message": turn.model_dump()}],
    })


def test_sdk_multiple_tools_and_isolation():
    first = Turn(tool_calls=[call("a"), call("b", "describe_table", table_name="orders")])
    with OpenAI(api_key="offline") as sdk:
        create = Mock(side_effect=[
            completion(first, "tool_calls"), completion(Turn(content="有 orders"), "stop"),
            completion(Turn(content="请确认时间范围"), "stop"),
        ])
        sdk.chat.completions.create = create
        agent = Agent(ChatClient(sdk, "test"), build_registry())
        assert agent.run("有哪些表") == "有 orders"
        assert agent.run("统计最近的营收") == "请确认时间范围"
    request = create.call_args_list[1].kwargs
    assert request["model"] == "test"
    def names(i):
        return {t["function"]["name"] for t in create.call_args_list[i].kwargs["tools"]}
    assert "list_tables" in names(0) and names(1) == names(0) - {"list_tables"}
    assert names(2) == names(0)
    messages = request["messages"]
    assert messages[2] == first.model_dump(exclude_none=True)
    assert [m["tool_call_id"] for m in messages[3:]] == ["a", "b"]
    assert json.loads(messages[3]["content"])["data"]["tables"] == ["orders"]
    assert len(create.call_args_list[2].kwargs["messages"]) == 2


def test_repair():
    model = Mock()
    model.chat.side_effect = [
        Turn(tool_calls=[call("a", "query_sql", sql="SELECT bad FROM orders")]),
        Turn(tool_calls=[call("b", "query_sql", sql="SELECT id FROM orders")]),
        Turn(content="订单号为 1"),
    ]
    executor = Mock(side_effect=[SQLValidationError("未知字段"),
                                QueryResult(columns=["id"], rows=[{"id": 1}])])
    assert Agent(model, build_registry(executor)).run("查订单") == "订单号为 1"
    feedback = model.chat.call_args_list[1].args[0][-1]
    assert json.loads(feedback["content"])["error"]["code"] == "sql_rejected"
    assert executor.call_count == 2


@pytest.mark.parametrize(("error", "attempts"), [(SQLValidationError("bad"), 4),
                                                 (RuntimeError("private"), 1)])
def test_stop_on_failure(error, attempts):
    model = Mock()
    model.chat.side_effect = [Turn(tool_calls=[call(str(i), "query_sql", sql=f"SELECT {i}")])
                              for i in range(6)]
    executor = Mock(side_effect=error)
    with pytest.raises(AgentError) as caught:
        Agent(model, build_registry(executor)).run("查数据")
    assert "private" not in str(caught.value)
    assert executor.call_count == attempts


@pytest.mark.parametrize(("steps", "calls"), [(1, 10), (8, 1)])
def test_budget_before_dispatch(steps, calls):
    model = Mock()
    model.chat.return_value = Turn(tool_calls=[call("a"), call("b")])
    registry = Mock()
    with pytest.raises(AgentError):
        Agent(model, registry, steps, calls).run("测试")
    registry.execute_call.assert_not_called()


@pytest.mark.parametrize("turn", [Turn(content=" "), Turn(tool_calls=[call("a"), call("a")])])
def test_bad_turn(turn):
    model = Mock()
    model.chat.return_value = turn
    with pytest.raises(ModelError):
        Agent(model, build_registry()).run("测试")


def test_model_error():
    sdk = Mock()
    client = ChatClient(sdk, "test")
    sdk.chat.completions.create.return_value = completion(Turn(content="部分回答"), "length")
    with pytest.raises(ModelError):
        client.chat([], [])
    sdk.chat.completions.create.side_effect = OpenAIError("private")
    with pytest.raises(ModelError) as caught:
        client.chat([], [])
    assert "private" not in str(caught.value)


def test_graph_rejects_duplicate_id_across_rounds():
    model = Mock()
    model.chat.return_value = Turn(tool_calls=[call("same")])
    trace = []
    with pytest.raises(ModelError, match="重复"):
        Agent(model, build_registry()).run("查表", trace.append)
    assert trace == ["调用 list_tables {}", "成功"]


def test_graph_budget_allows_last_answer_and_resets_between_runs():
    model = Mock()
    rounds = [Turn(tool_calls=[call(str(i))]) for i in range(15)]
    model.chat.side_effect = rounds + [Turn(content="完成"), rounds[0], Turn(content="再次完成")]
    agent = Agent(model, build_registry(), max_steps=16, max_calls=15)
    trace = []
    assert agent.run("第一问", trace.append) == "完成"
    assert agent.run("第二问") == "再次完成"
    assert len(trace) == 30
    assert len(model.chat.call_args.args[0]) == 4


def test_graph_recovers_from_malformed_arguments():
    model = Mock()
    bad = ToolCall(id="bad", function=Function(name="query_sql", arguments="{"))
    model.chat.side_effect = [Turn(tool_calls=[bad]), Turn(content="参数有误")]
    executor = Mock()
    assert Agent(model, build_registry(executor)).run("查询") == "参数有误"
    feedback = model.chat.call_args.args[0][-1]
    assert feedback["tool_call_id"] == "bad"
    assert json.loads(feedback["content"])["error"]["code"] == "invalid_arguments"
    executor.assert_not_called()


def test_default_react_budget_reserves_round_100():
    model = Mock()
    model.chat.side_effect = [
        Turn(tool_calls=[call(f"{i}-a"), call(f"{i}-b")]) for i in range(99)
    ] + [Turn(content="完成")]
    report = Agent(model, build_registry()).run_report("查看表")
    assert (report.steps, report.tool_calls) == (100, 198)
    assert model.chat.call_args_list[-2].args[1]
    assert model.chat.call_args.args[1] == []
    assert "工具全部关闭" in model.chat.call_args.args[0][0]["content"]


def test_final_turn_reports_unfinished_items_without_claiming_completion():
    model = Mock()
    model.chat.side_effect = [
        Turn(tool_calls=[call("a", "todoWrite", todos=[dict(description="统计金额", status="pending")])]),
        Turn(content="当前没有金额证据。"),
    ]
    report = Agent(model, build_registry(), max_steps=2).run_report("查金额")
    assert "未确认完成" in report.answer and "统计金额" in report.answer
    assert report.tasks[0]["status"] == "pending"


def test_probe_budget_distinct_calls_per_run():
    model = Mock()
    executor = Mock(return_value=QueryResult(columns=["candidate"], rows=[]))
    agent = Agent(model, build_registry(executor))
    batch = [call(str(i), "probe_values", table_name="orders", column="status", keyword=word)
             for i, word in enumerate(["a", "a", "b", "c", "d"])]
    model.chat.side_effect = [Turn(tool_calls=batch), Turn(content="确认口径"), Turn(content="新问题")]
    report = agent.run_report("探查")
    assert executor.call_count == 3
    assert [x["error_code"] for x in report.trace] == [None, "duplicate_probe", None, None, "probe_limit"]
    agent.run("再查")
    assert ["probe_values" in {s["function"]["name"] for s in req.args[1]}
            for req in model.chat.call_args_list] == [True, False, True]


def test_historical_result_is_compact_and_preserves_ledger():
    model = Mock()
    rows = [{"region": "华东", "quantity": None}, {"region": "华北", "quantity": 0}] * 20
    executor = Mock(return_value=QueryResult(columns=["region", "quantity"], rows=rows))
    model.chat.side_effect = [
        Turn(tool_calls=[call("q", "query_sql", sql="SELECT region, quantity FROM orders")]),
        Turn(tool_calls=[call("t")]), Turn(content="完成")]
    report = Agent(model, build_registry(executor)).run_report("查明细")
    before = model.chat.call_args_list[1].args[0][3]
    after = model.chat.call_args_list[2].args[0][3]
    assert before["tool_call_id"] == after["tool_call_id"] == "q"
    assert len(after["content"]) < len(before["content"])
    data = json.loads(after["content"])["data"]
    assert [dict(zip(data["columns"], row)) for row in data["rows"]] == rows
    assert json.loads(before["content"])["data"]["rows"] == report.evidence["E1"]["data"]["rows"] == rows


def test_probes_and_pending_batch_survive_pause():
    from data_agent.agent.execution import Execution, RunInterrupted, execution
    from langgraph.checkpoint.memory import InMemorySaver

    model = Mock()
    executor = Mock(return_value=QueryResult(columns=["candidate"], rows=[]))
    agent = Agent(model, build_registry(executor))
    model.chat.side_effect = [
        Turn(tool_calls=[call(str(i), "probe_values", table_name="orders", column="status", keyword=word)
                         for i, word in enumerate(["a", "b", "c", "d"])]),
        Turn(content="请确认取值")]
    saver = InMemorySaver()
    control = Execution(lambda: executor.call_count == 2, agent.builder.compile(checkpointer=saver), "test")
    token = execution.set(control)
    try:
        with pytest.raises(RunInterrupted):
            agent.run("查状态")
    finally:
        execution.reset(token)
    snapshot = control.graph.get_state(control.config).values
    assert len(snapshot["report"]["probes"]) == 2
    token = execution.set(Execution(lambda: False, agent.builder.compile(checkpointer=saver), "test", resume=True))
    try:
        report = agent.run_report("查状态")
    finally:
        execution.reset(token)
    assert executor.call_count == 3
    assert report.trace[-1]["error_code"] == "probe_limit"
    assert [step["call_id"] for step in report.trace] == ["0", "1", "2", "3"]

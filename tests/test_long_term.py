import json
from unittest.mock import Mock

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.memory import InMemoryStore
from langgraph.store.sqlite import SqliteStore

from data_agent.agent.long_term import LongTermMemory
from data_agent.agent.runtime import Agent
from data_agent.llm.client import Function, ToolCall, Turn
from data_agent.query.executor import QueryResult
from data_agent.query.sql_guard import SQLValidationError
from data_agent.tools import build_registry


def test_rolling_summary_reopen_and_clear(tmp_path):
    path = str(tmp_path / "dialog.db")
    model = Mock()
    model.chat.return_value = Turn(content="按已支付统计。" + "略" * 800)
    with SqliteSaver.from_conn_string(path) as saver:
        agent = Agent(model, build_registry(), checkpointer=saver)
        for q in ["分析第一季度营收"] + [f"问题{i}" for i in range(20)]:
            agent.run(q, thread_id="first")
    with SqliteSaver.from_conn_string(path) as saver:
        agent = Agent(model, build_registry(), checkpointer=saver)
        summary = agent.memory.summary("first")
        assert len(summary) <= 1600 and "第一季度" in summary and "问题13" in summary
        assert len(agent.memory.history("first")) == 12
        agent.run("之前是什么季度", thread_id="first")
        assert "第一季度" in model.chat.call_args.args[0][1]["content"]
        assert not agent.memory.summary("second")
        agent.memory.clear("first")
        assert not agent.memory.summary("first")


def test_scope_and_preferences():
    store = InMemoryStore()
    saver = InMemorySaver()
    model = Mock()
    model.chat.return_value = Turn(content="ok")
    for user, scope in [("a","orders"), ("b","orders"), ("a","other")]:
        mem = LongTermMemory(store, user, scope)
        agent = Agent(model, build_registry(), long_term=mem, checkpointer=saver)
        assert not mem.items() and not agent.memory.history("same")
        mem.remember("单位", "元")
        mem.remember("单位", "万元")
        agent.run("查营收", thread_id="same")
        agent.run("查营收", thread_id="second")
        assert "万元" in model.chat.call_args.args[0][1]["content"]
        assert len(model.chat.call_args.args[0]) == 3
        mem.forget("pref:单位")
        assert not mem.items()
        mem.remember("单位", "万元")


def query():
    sql = "SELECT SUM(amount) AS revenue FROM orders WHERE status='paid' AND region='private-value' LIMIT 12"
    return Turn(tool_calls=[ToolCall(id="x", function=Function(
        name="query_sql", arguments=json.dumps({"sql": sql})))])


def test_sqlite_store_cross_session(tmp_path):
    path = str(tmp_path / "memory.db")
    model = Mock()
    model.chat.side_effect = [query(), Turn(content="金额 98765"), Turn(content="ok")]
    executor = Mock(return_value=QueryResult(columns=["revenue"], rows=[{"revenue": 98765}]))
    with SqliteStore.from_conn_string(path) as store:
        store.setup()
        mem = LongTermMemory(store, "a", "demo")
        agent = Agent(model, build_registry(executor), long_term=mem)
        agent.run("查营收", thread_id="one")
        assert not mem.recall("天气如何")
    with SqliteStore.from_conn_string(path) as store:
        store.setup()
        mem = LongTermMemory(store, "a", "demo")
        agent = Agent(model, build_registry(executor), long_term=mem)
        agent.run("统计销售额", thread_id="two")
        data = model.chat.call_args.args[0][1]["content"]
        assert "SUM(amount)" in data and "query_sql" in data and "?" in data
        assert "98765" not in data and "private-value" not in data and "12" not in data
        executor.assert_called_once()
        mem.clear()
        assert not mem.items()


def test_no_learning_from_rejected_sql():
    model = Mock()
    model.chat.side_effect = [query(), Turn(content="查询失败")]
    mem = LongTermMemory(InMemoryStore(), "a", "demo")
    agent = Agent(model, build_registry(Mock(side_effect=SQLValidationError("拒绝"))), long_term=mem)
    agent.run("营收", thread_id="t")
    assert not mem.items()


def test_method_reuse_and_limits():
    mem = LongTermMemory(InMemoryStore(), "a", "db")
    for n in range(52):
        msg = {"role": "assistant", "tool_calls": [{
            "id": "q", "function": {"name": "query_sql",
                "arguments": json.dumps({"sql": f"SELECT region, SUM(amount) AS v{n} FROM orders WHERE status='paid' GROUP BY region"})}
        }]}
        mem.learn("各地区营收", [msg, {"role": "tool", "tool_call_id": "q", "content": '{"ok":true}'}])
    assert len(mem.items()) == 50
    matches = mem.recall("区域销售额")["历史分析方法"]
    assert len(matches) == 2
    method = matches[0]["queries"][0]["analysis"]
    assert method == {"聚合": ["SUM"], "分组": ["region"], "筛选": ["status"]}


def test_long_term_failure_does_not_drop_answer():
    store = Mock()
    store.search.side_effect = RuntimeError("unavailable")
    mem = LongTermMemory(store, "a", "db")
    model = Mock()
    model.chat.return_value = Turn(content="继续回答")
    agent = Agent(model, build_registry(), long_term=mem)
    assert agent.run("问", thread_id="chat") == "继续回答"
    assert len(agent.memory.history("chat")) == 2

import json
import os
import threading
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fakeredis import FakeRedis
from fastapi.testclient import TestClient

from data_agent.agent.runtime import Agent
from data_agent.api.main import create_app
from data_agent.llm.client import Function, ToolCall, Turn
from data_agent.tools import build_registry


def events(response):
    assert response.status_code == 200
    return [dict(line.split(": ", 1) for line in block.splitlines())
            for block in response.text.split("\n\n") if block.startswith("event:")]


@pytest.mark.parametrize("real", [False, True])
def test_two_nodes(real):
    if real and not os.getenv("TEST_RUN_REDIS"):
        pytest.skip("requires isolated Redis and MySQL")
    shared = FakeRedis(decode_responses=True) if not real else None
    model = Mock()
    entered, release = threading.Event(), threading.Event()
    def first(*args):
        entered.set()
        assert release.wait(10)
        return Turn(tool_calls=[ToolCall(id="pending", function=Function(name="list_tables", arguments="{}"))])
    model.chat.side_effect = first

    def node():
        saver = memory = None
        client = shared
        if real:
            from redis import Redis
            from data_agent.config import DatabaseSettings, ModelSettings
            from data_agent.agent.mysql_memory import mysql_memory
            client = Redis.from_url(os.environ["TEST_RUN_REDIS"], decode_responses=True)
            saver, memory = mysql_memory(DatabaseSettings(_env_file=".env"), ModelSettings(_env_file=".env"))
        agent = Agent(model, build_registry(), checkpointer=saver, long_term=memory)
        return TestClient(create_app(agent, "test", redis_client=client),
                          headers={"Authorization": "Bearer test"})

    body = dict(thread_id=uuid4().hex, question="有哪些表")
    with node() as a, node() as b:
        rid = a.post("/agent/runs", json=body).json()["run_id"]
        path = "/agent/runs/" + rid
        assert entered.wait(5)
        assert b.post("/agent/runs", json=body).status_code == 409
        assert b.post("/agent/query", json=body).status_code == 409
        assert b.post(path + "/stop").json()["status"] == "stopping"
        release.set()
        paused = events(b.get(path + "/stream"))
        assert [e["event"] for e in paused] == ["start", "paused"]
        state = b.app.state.runs.graph.get_state({"configurable": {"thread_id": rid}})
        assert state.next == ("tools",)
        assert state.interrupts[0].value == "tools"
        model.chat.side_effect = [Turn(content="orders")]
        assert b.post(path + "/resume").status_code == 200
        tail = events(a.get(path + "/stream", headers={"Last-Event-ID": paused[-1]["id"]}))
        assert [e["event"] for e in tail] == ["start", "progress", "progress", "report", "done"]
        assert model.chat.call_count == 2
        assert model.chat.call_args.args[0][-1]["tool_call_id"] == "pending"
        assert json.loads(tail[-2]["data"])["answer"] == "orders"
        assert events(b.get(path + "/stream")) == paused + tail
        assert a.get(path).json()["status"] == "completed"
        assert a.post(path + "/resume").status_code == 409


def test_pause_between_tools_preserves_evidence():
    from data_agent.query.executor import QueryResult

    started, release = threading.Event(), threading.Event()
    def execute(sql):
        started.set()
        assert release.wait(5)
        return QueryResult(columns=["id"], rows=[dict(id=1)])
    executor = Mock(side_effect=execute)
    model = Mock()
    model.chat.side_effect = [
        Turn(tool_calls=[
            ToolCall(id="first", function=Function(name="query_sql",
                     arguments=json.dumps({"sql": "SELECT id FROM orders"}))),
            ToolCall(id="second", function=Function(name="list_tables", arguments="{}"))]),
        Turn(content="查询完成 [E1]"),
    ]
    with TestClient(create_app(Agent(model, build_registry(executor)), "test"),
                    headers={"Authorization": "Bearer test"}) as client:
        rid = client.post("/agent/runs", json=dict(thread_id="t", question="订单")).json()["run_id"]
        path = "/agent/runs/" + rid
        assert started.wait(3)
        client.post(path + "/stop")
        release.set()
        assert events(client.get(path + "/stream"))[-1]["event"] == "paused"
        assert client.post(path + "/resume").status_code == 200
        report = json.loads(events(client.get(path + "/stream"))[-2]["data"])
        assert executor.call_count == 1
        assert report["evidence"]["E1"]["data"]["rows"] == [{"id": 1}]
        assert [item["call_id"] for item in report["trace"]] == ["first", "second"]


@pytest.mark.skipif(not os.getenv("TEST_RUN_REDIS"), reason="requires Redis and loopback sockets")
def test_http_disconnect_and_replay():
    import socket
    import time
    import httpx
    import uvicorn
    from redis import Redis

    waiting = threading.Event()
    def chat(*args):
        assert waiting.wait(10)
        return Turn(content="完成")
    model = Mock()
    model.chat.side_effect = chat
    redis = Redis.from_url(os.environ["TEST_RUN_REDIS"], decode_responses=True)
    app = create_app(Agent(model, build_registry()), "test", redis_client=redis)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.01)
            with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}",
                              headers={"Authorization": "Bearer test"}, trust_env=False) as client:
                with client.stream("POST", "/agent/stream",
                                   json=dict(thread_id=uuid4().hex, question="你好")) as stream:
                    lines = stream.iter_lines()
                    assert next(lines) == "event: start"
                    cursor = next(lines).split(": ")[1]
                    rid = json.loads(next(lines)[6:])["run_id"]
                waiting.set()
                path = "/agent/runs/" + rid
                for _ in range(100):
                    if client.get(path).json()["status"] == "completed":
                        break
                    time.sleep(.02)
                assert client.get(path).json()["status"] == "completed"
                replay = events(client.get(path + "/stream", headers={"Last-Event-ID": cursor}))
                assert [e["event"] for e in replay] == ["report", "done"]
                assert model.chat.call_count == 1
        finally:
            waiting.set()
            server.should_exit = True
            thread.join(5)


def test_resume_orphaned_run_on_another_worker():
    """Lose the first worker after one tool checkpoint, without calling /stop."""
    from data_agent.agent.execution import Execution, execution
    from data_agent.api.runs import Runs
    from data_agent.query.executor import QueryResult

    shared = FakeRedis(decode_responses=True)
    executor = Mock(return_value=QueryResult(columns=["id"], rows=[dict(id=7)]))
    model = Mock()
    model.chat.side_effect = [
        Turn(tool_calls=[
            ToolCall(id="first", function=Function(name="query_sql",
                     arguments=json.dumps({"sql": "SELECT id FROM orders"}))),
            ToolCall(id="next", function=Function(name="list_tables", arguments="{}"))]),
        Turn(content="订单 [E1]"),
    ]
    first = Runs(Agent(model, build_registry(executor)), shared)
    rid = uuid4().hex
    shared.hset(first.key(rid), mapping=dict(thread_id="orders", question="订单", status="running"))

    def check():
        if executor.called:
            raise RuntimeError("worker lost")
        return False

    token = execution.set(Execution(check, first.graph, rid))
    try:
        with pytest.raises(RuntimeError, match="worker lost"):
            first.agent.run_report("订单", thread_id="orders")
    finally:
        execution.reset(token)

    app = create_app(Agent(model, build_registry(executor)), "test", redis_client=shared)
    with TestClient(app, headers={"Authorization": "Bearer test"}) as client:
        path = "/agent/runs/" + rid
        assert client.get(path).json()["status"] == "interrupted"
        assert client.post(path + "/resume").status_code == 200
        tail = events(client.get(path + "/stream"))
        assert tail[-2]["event"] == "report"
        report = json.loads(tail[-2]["data"])
        assert report["evidence"]["E1"]["data"]["rows"] == [{"id": 7}]
        assert [item["call_id"] for item in report["trace"]] == ["first", "next"]
        assert executor.call_count == 1
        assert model.chat.call_count == 2
        assert app.state.runs.saver.get_tuple({"configurable": {"thread_id": rid}}) is None


def test_repeated_interrupts_and_completed_turn_recovery():
    from data_agent.agent.execution import Execution, RunInterrupted, execution
    from data_agent.api.runs import Runs

    model = Mock()
    model.chat.return_value = Turn(content="完成")
    agent = Agent(model, build_registry())
    runs = Runs(agent, FakeRedis(decode_responses=True))
    rid = uuid4().hex

    def run(stop, resume):
        token = execution.set(Execution(lambda: stop, runs.graph, rid, resume))
        try:
            return agent.run_report("你好", thread_id="t")
        finally:
            execution.reset(token)

    with pytest.raises(RunInterrupted):
        run(True, False)
    assert not model.chat.called
    with pytest.raises(RunInterrupted):
        run(True, True)
    assert not model.chat.called
    assert run(False, True).answer == "完成"
    # The conversation was committed, but the worker did not emit done.
    assert run(False, True).answer == "完成"
    assert len(agent.memory.history("t")) == 2
    assert model.chat.call_count == 1

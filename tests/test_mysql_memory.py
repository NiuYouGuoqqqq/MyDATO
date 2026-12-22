import os
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from data_agent.agent.mysql_memory import MemoryDB, MySQLSaver, mysql_memory
from data_agent.agent.runtime import Agent
from data_agent.api.main import create_app
from data_agent.config import DatabaseSettings, MemorySettings, ModelSettings
from data_agent.llm.client import ModelError, Turn
from data_agent.tools import build_registry


def test_no_shared_account():
    db = DatabaseSettings(user="reader", password="read", database="demo")
    with pytest.raises(ValueError):
        MemoryDB(MemorySettings(user="reader", password="write"), db)


def test_failed_input_not_saved():
    backend = Mock()
    saver = MySQLSaver(backend)
    saver.put({"configurable": {"thread_id": "a"*64 + ":test"}},
              {"id": "failed", "updated_channels": ["question"]}, {}, {})
    backend.cursor.assert_not_called()


@pytest.mark.skipif(os.getenv("DATA_AGENT_TEST_MYSQL") != "1", reason="requires memory schema")
def test_mysql_reopen_failure_scope_and_clear():
    db = DatabaseSettings(_env_file=".env")
    model = ModelSettings(_env_file=".env")
    user = str(uuid4())
    llm = Mock()
    llm.chat.return_value = Turn(content="已收到 ✅")

    def reopen(owner=user):
        saver, memory = mysql_memory(db, model, owner)
        return Agent(llm, build_registry(), checkpointer=saver, long_term=memory, max_history_turns=1)

    first = reopen()
    try:
        first.long_term.remember("单位", "万元")
        first.run("第一季度营收", thread_id="demo")
        first.run("继续", thread_id="demo")
        llm.chat.side_effect = ModelError("offline")
        with pytest.raises(ModelError):
            first.run("失败", thread_id="demo")
        other = reopen("other-" + user)
        assert not other.memory.history("demo") and not other.long_term.items()
        agent = reopen()
        assert [m["content"] for m in agent.memory.history("demo")] == ["继续", "已收到 ✅"]
        assert "第一季度" in agent.memory.summary("demo")
        assert agent.long_term.recall("营收")["用户偏好"]["单位"] == "万元"
        with TestClient(create_app(agent, "test")) as client:
            headers = {"Authorization": "Bearer test"}
            assert client.get("/agent/threads").status_code == 401
            assert client.get("/agent/history?thread_id=demo").status_code == 401
            assert client.get("/agent/threads", headers=headers).json() == [
                {"id": "demo", "title": "第一季度营收"}]
            assert len(client.get("/agent/history?thread_id=demo", headers=headers).json()) == 2
        agent.memory.clear("demo")
        assert not reopen().memory.history("demo")
        assert agent.long_term.items()
    finally:
        first.memory.clear("demo")
        first.long_term.clear()

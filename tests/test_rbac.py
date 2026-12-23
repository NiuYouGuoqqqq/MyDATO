import os
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from data_agent.access import Filter, ScopedDatabase, identities
from data_agent.api import main
from data_agent.catalog.mysql import Snapshot, Table
from data_agent.config import DatabaseSettings
from data_agent.llm.client import Turn
from data_agent.query.sql_guard import SQLValidationError, validate_sql
from data_agent.tools import build_registry


@pytest.fixture
def scoped():
    rule = Filter(column="region", values=["east"])
    db = ScopedDatabase(user="test", password="test", database="demo",
                        grants={"orders": [rule], "customers": [rule]})
    db.__dict__["catalog"] = Mock()
    db.catalog.get.return_value = Snapshot({
        name: Table("", {"id": {"type": "int"}, "region": {"type": "varchar(12)"}})
        for name in db.grants}, {})
    return db


@pytest.mark.parametrize("sql,expected", [
    ("SELECT id FROM orders WHERE id = 2 OR 1=1 ORDER BY id", [(1,), (3,)]),
    ("SELECT COUNT(*) FROM orders", [(2,)]),
    ("SELECT id FROM orders WHERE id IN (SELECT id FROM customers)", [(1,)]),
    ("WITH t AS (SELECT id FROM orders) SELECT id FROM t UNION SELECT id FROM customers ORDER BY id",
     [(1,), (3,), (4,)]),
    ("SELECT id FROM orders UNION ALL SELECT id FROM customers", [(1,), (3,), (1,), (4,)]),
    ("SELECT a.id,b.id AS other FROM orders a LEFT JOIN customers b ON a.id=b.id ORDER BY a.id",
     [(1, 1), (3, None)]),
    ("SELECT a.id FROM orders a JOIN customers b ON a.id=b.id JOIN orders c ON b.id=c.id", [(1,)]),
    ("SELECT count(*) FROM (SELECT id FROM orders UNION ALL SELECT id FROM customers) t", [(4,)]),
])
def test_row_scope(scoped, sql, expected):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE orders(id INT,region TEXT);
            CREATE TABLE customers(id INT,region TEXT);
            INSERT INTO orders VALUES(1,'east'),(2,'west'),(3,'east');
            INSERT INTO customers VALUES(1,'east'),(3,'west'),(4,'east');
        """)
        assert db.execute(validate_sql(sql, settings=scoped)).fetchall() == expected


@pytest.mark.parametrize("sql", [
    "SELECT * FROM products", "SELECT id FROM orders UNION SELECT id FROM products",
    "SELECT a.id FROM orders a JOIN customers b", "SELECT * FROM orders CROSS JOIN customers",
    "WITH x AS (SELECT id FROM products) SELECT id FROM x", "SELECT secret FROM orders",
    "SELECT * FROM other.orders", "DELETE FROM orders",
])
def test_denied(scoped, sql):
    with pytest.raises(SQLValidationError):
        validate_sql(sql, settings=scoped)


def test_bad_grant(scoped):
    scoped.grants["orders"] = [Filter(column="region", values=[0])]
    with pytest.raises(SQLValidationError):
        validate_sql("SELECT * FROM orders", settings=scoped)


@pytest.fixture
def users(monkeypatch):
    a, b = uuid4().hex, uuid4().hex
    monkeypatch.setenv("DATA_AGENT_TOKEN_ALICE", a)
    monkeypatch.setenv("DATA_AGENT_TOKEN_BOB", b)
    monkeypatch.setenv("DATA_AGENT_RBAC_FILE", "rbac.example.yaml")
    monkeypatch.setenv("DATA_AGENT_DB_ALLOWED_COLUMNS",
                       '{"orders":["id","region","customer_id","product_id"],"customers":["id","region"],"products":["id"]}')
    return a, b


def test_duplicate_tokens(users, monkeypatch):
    monkeypatch.setenv("DATA_AGENT_TOKEN_BOB", users[0])
    db = DatabaseSettings(user="test", password="test", database="test")
    with pytest.raises(ValueError):
        list(identities(Path("rbac.example.yaml"), db))


def test_identity_isolation(users, monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_AGENT_RBAC_FILE", str(Path("rbac.example.yaml").resolve()))
    monkeypatch.delenv("DATA_AGENT_REDIS_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main, "mysql_memory", lambda *a: None)
    monkeypatch.setattr(main.ChatClient, "chat", lambda *a: Turn(content="OK"))
    for key in ("OPENAI_API_KEY", "DATA_AGENT_MODEL", "DATA_AGENT_DB_USER",
                "DATA_AGENT_DB_PASSWORD", "DATA_AGENT_DB_DATABASE"):
        monkeypatch.setenv(key, "test")
    monkeypatch.setenv("DATA_AGENT_API_TOKEN", "x"*32)
    with TestClient(main.create_app()) as client:
        def auth(token):
            client.headers["Authorization"] = "Bearer " + token
        body = dict(thread_id="same", question="你好")
        auth("x"*32)
        assert client.post("/agent/runs", json=body).status_code == 401
        auth(users[0])
        assert client.post("/agent/runs", json={**body, "roles": ["analyst"]}).status_code == 422
        rid = client.post("/agent/runs", json=body).json()["run_id"]
        path = "/agent/runs/" + rid
        assert "event: done" in client.get(path + "/stream").text
        assert client.get("/agent/history?thread_id=same").json()
        auth(users[1])
        assert client.get("/agent/history?thread_id=same").json() == []
        for suffix in ("", "/stream", "/stop", "/resume"):
            method = client.post if suffix in ("/stop", "/resume") else client.get
            assert method(path + suffix).status_code == 404


@pytest.mark.skipif(os.getenv("DATA_AGENT_TEST_RBAC") != "1", reason="requires pristine demo DB")
def test_mysql_grants(users):
    db = DatabaseSettings(_env_file=".env")
    east, analyst = [build_registry(settings=scoped) for _, _, scoped in identities(Path("rbac.example.yaml"), db)]
    for registry, count in [(east, 3), (analyst, 12)]:
        result = registry.execute("query_sql", {"sql": "SELECT COUNT(*) AS n FROM orders o JOIN customers c ON o.customer_id=c.id JOIN products p ON p.id=o.product_id"})
        assert result["data"]["rows"] == [{"n": count}], result
    assert east.execute("probe_values", dict(table_name="orders", column="region", keyword="华"))["data"]["values"] == ["华东"]
    result = east.execute("query_sql", {"sql": "WITH t AS (SELECT region FROM orders) SELECT region FROM t UNION SELECT region FROM customers"})
    assert result["data"]["rows"] == [{"region": "华东"}], result


def test_role_union_and_integer_grants(scoped):
    scoped.grants["orders"].append(Filter(column="id", values=[2]))
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("CREATE TABLE orders(id INT,region TEXT);"
                         "INSERT INTO orders VALUES(1,'east'),(2,'west'),(3,'west');")
        sql = validate_sql("SELECT id FROM orders ORDER BY id", settings=scoped)
        assert db.execute(sql).fetchall() == [(1,), (2,)]


@pytest.mark.skipif(os.getenv("DATA_AGENT_TEST_RBAC") != "1", reason="requires pristine demo DB")
def test_real_api_roles(users, monkeypatch):
    from data_agent.llm.client import Function, ToolCall

    def chat(self, messages, tools):
        if messages[-1]["role"] == "tool":
            return Turn(content="完成")
        return Turn(tool_calls=[ToolCall(id="c1", function=Function(
            name="query_sql", arguments='{"sql":"SELECT COUNT(*) AS n FROM orders"}'))])

    monkeypatch.setattr(main.ChatClient, "chat", chat)
    monkeypatch.setenv("DATA_AGENT_REDIS_URL", os.environ["TEST_RUN_REDIS"])
    body = dict(thread_id=uuid4().hex, question="订单数量")
    with TestClient(main.create_app()) as client:
        for token, expected in zip(users, [3, 12]):
            client.headers["Authorization"] = "Bearer " + token
            assert client.get("/agent/history", params={"thread_id": body["thread_id"]}).json() == []
            report = client.post("/agent/query", json=body).json()
            assert report["evidence"]["E1"]["data"]["rows"] == [{"n": expected}]

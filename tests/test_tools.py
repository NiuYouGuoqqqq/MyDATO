import json
from datetime import date
from decimal import Decimal
from unittest.mock import Mock

import pytest

from data_agent.config import DatabaseSettings
from data_agent.query.executor import QueryResult, execute_sql
from data_agent.tools import Tool, ToolArgs, ToolRegistry, build_registry


def test_schemas():
    schemas = build_registry().schemas()
    assert all(item["type"] == "function" for item in schemas)
    params = {item["function"]["name"]: item["function"]["parameters"] for item in schemas}
    assert set(params) == {"todoWrite", "get_schema", "lookup_term", "probe_values", "list_tables", "describe_table", "get_metric", "query_sql", "time_range", "calculate", "group_share", "contribution", "charts"}
    assert all(p["additionalProperties"] is False for p in params.values())
    assert params["query_sql"]["required"] == ["sql"]
    assert params["list_tables"]["properties"] == {}


def test_duplicate_registration():
    registry = ToolRegistry()
    tool = Tool("example", "example", ToolArgs, lambda: {"n": 1})
    registry.register(tool)
    with pytest.raises(ValueError):
        registry.register(tool)
    assert registry.execute("example", {}) == {"ok": True, "data": {"n": 1}}


def test_catalog():
    registry = build_registry()
    assert "orders" in registry.execute("list_tables", {})["data"]["tables"]
    table = registry.execute("describe_table", '{"table_name":"orders"}')["data"]
    assert table["columns"] == ["amount", "id", "paid_at", "status"]
    metric = registry.execute("get_metric", {"metric_name": "revenue"})["data"]
    assert metric["table"] == table["table"]
    assert metric["expression"] == "SUM(amount)"
    assert metric["filter"] == "status = 'paid'"


@pytest.mark.parametrize(("name", "args", "code"), [
    ("unregistered", {}, "unknown_tool"),
    ("query_sql", "{", "invalid_arguments"),
    ("query_sql", "[]", "invalid_arguments"),
    ("query_sql", {"sql": 1}, "invalid_arguments"),
    ("query_sql", {"sql": "   "}, "invalid_arguments"),
    ("query_sql", {"sql": "SELECT 1", "max_rows": 9999}, "invalid_arguments"),
    ("list_tables", {"extra": True}, "invalid_arguments"),
    ("describe_table", {}, "invalid_arguments"),
    ("describe_table", {"table_name": "users"}, "unknown_table"),
    ("get_metric", {"metric_name": "profit"}, "unknown_metric"),
])
def test_invalid_calls_never_execute(name, args, code):
    executor = Mock()
    result = build_registry(executor).execute(name, args)
    assert not result["ok"] and result["error"]["code"] == code
    executor.assert_not_called()


def test_guard_before_connection(monkeypatch):
    connect = Mock()
    monkeypatch.setattr("data_agent.query.connection.pymysql.connect", connect)
    settings = DatabaseSettings(user="reader", password="test", database="demo")
    registry = build_registry(lambda sql: execute_sql(sql, settings))
    result = registry.execute("query_sql", {"sql": "DELETE FROM orders"})
    assert result["error"]["code"] == "sql_rejected"
    connect.assert_not_called()


def test_tool_message():
    executor = Mock(return_value=QueryResult(
        columns=["amount", "paid_at"],
        rows=[{"amount": Decimal("12.50"), "paid_at": date(2026, 1, 1)}],
    ))
    registry = build_registry(executor)
    sql = "SELECT amount, paid_at FROM orders"
    message = registry.execute_call("call_1", "query_sql", json.dumps({"sql": sql}))
    executor.assert_called_once_with(sql)
    assert message["role"] == "tool" and message["tool_call_id"] == "call_1"
    data = json.loads(message["content"])["data"]
    assert data["rows"] == [{"amount": "12.50", "paid_at": "2026-01-01"}]
    assert data["row_count"] == 1


def test_hide_backend_errors(caplog):
    registry = build_registry(Mock(side_effect=RuntimeError("private connection info")))
    result = registry.execute("query_sql", {"sql": "SELECT 1"})
    assert result["error"]["code"] == "execution_failed"
    assert "private connection info" not in str(result) + caplog.text

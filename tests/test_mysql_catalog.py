from unittest.mock import MagicMock

import pytest

from data_agent.catalog import mysql
from data_agent.config import DatabaseSettings
from data_agent.query.sql_guard import SQLValidationError, validate_sql
from data_agent.tools import build_registry


def settings(**kwargs):
    return DatabaseSettings(user="reader", password="test", database="demo", **kwargs)


def column(table, name):
    return (table, "表注释", name, "int", "NO", "PRI" if name == "id" else "", "字段注释")


@pytest.fixture
def metadata(monkeypatch):
    connection = MagicMock()
    monkeypatch.setattr(mysql, "readonly_connection", connection)
    return connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value


def test_shared_catalog(metadata):
    config = settings(allowed_columns={"sales": {"id", "item_id"}, "items": {"id"}})
    metadata.fetchall.side_effect = [
        [column("sales", "id"), column("sales", "item_id"), column("sales", "secret"),
         column("items", "id"), column("hidden", "id")],
        [("sales", "item_id", "items", "id"), ("sales", "id", "hidden", "id")],
    ]
    registry = build_registry(settings=config)
    assert registry.execute("list_tables", {})["data"]["tables"] == ["items", "sales"]
    assert registry.execute("get_schema", {})["data"]["index"] == {"sales": ["id", "item_id"], "items": ["id"]}
    table = registry.execute("describe_table", {"table_name": "sales"})["data"]
    assert table["fields"]["id"] == dict(type="int", primary_key=True, nullable=False, comment="字段注释")
    assert table["columns"] == ["id", "item_id"]
    assert table["foreign_keys"] == [dict(column="item_id", referenced_table="items", referenced_column="id")]
    assert registry.execute("query_sql", {"sql": "SELECT secret FROM sales"})["error"]["code"] == "sql_rejected"
    assert "secret" not in validate_sql("SELECT * FROM sales", settings=config)
    assert metadata.execute.call_count == 2
    for call in metadata.execute.call_args_list:
        assert "DATABASE()" in call.args[0]
        assert call.args[1] == (("sales", "items"),)


def test_refresh_and_expiry(metadata, monkeypatch):
    config = settings(catalog_ttl_seconds=10)
    rows = [column("orders", c) for c in ("amount", "status", "paid_at")]
    metadata.fetchall.side_effect = [rows, [], rows[1:], [], [], []]
    clock = MagicMock(return_value=1)
    monkeypatch.setattr(mysql, "monotonic", clock)
    registry = build_registry(settings=config)
    assert registry.execute("get_metric", {"metric_name": "revenue"})["ok"]
    config.catalog.get(refresh=True)
    assert not registry.execute("get_metric", {"metric_name": "revenue"})["ok"]
    with pytest.raises(SQLValidationError):
        validate_sql("SELECT amount FROM orders", settings=config)
    clock.return_value = 11
    assert registry.execute("list_tables", {})["data"]["tables"] == []
    with pytest.raises(SQLValidationError):
        validate_sql("SELECT * FROM orders", settings=config)


def test_cache_isolation_and_failed_refresh(metadata):
    a, b = settings(), settings(allowed_columns={})
    metadata.fetchall.side_effect = [[column("orders", "id")], [], TimeoutError, TimeoutError]
    assert a.catalog.get().columns == {"orders": {"id"}}
    assert b.catalog.get().columns == {}
    with pytest.raises(TimeoutError):
        a.catalog.get(refresh=True)
    with pytest.raises(TimeoutError):
        a.catalog.get()


def test_mysql_tool_execution(metadata, monkeypatch):
    config = settings(allowed_columns={"products": {"price"}})
    metadata.fetchall.side_effect = [[column("products", "price")], []]
    connection = MagicMock()
    monkeypatch.setattr("data_agent.query.executor.readonly_connection", connection)
    cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.description = [("price",)]
    cursor.fetchmany.return_value = [(5,)]
    result = build_registry(settings=config).execute("query_sql", {"sql": "SELECT price FROM products"})
    assert result["data"]["rows"] == [{"price": 5}]
    assert "LIMIT 101" in cursor.execute.call_args.args[0]  # one sentinel row


def test_disambiguation_scoped_to_catalog(metadata):
    config = settings(allowed_columns={"sales": {"id", "item_id"}, "items": {"id"}})
    metadata.fetchall.side_effect = [
        [column("sales", "id"), column("sales", "item_id"), column("sales", "secret"),
         column("items", "id")],
        [("sales", "item_id", "items", "id"), ("sales", "id", "hidden", "id")],
    ]
    executor = MagicMock()
    registry = build_registry(executor, settings=config)
    schema = registry.execute("get_schema", {"table_names": ["sales", "items"]})["data"]["schema"]
    assert "sales.item_id = items.id" in schema
    assert "Primary Key" in schema and "字段注释" in schema
    assert "secret" not in schema and "hidden" not in schema
    assert not registry.execute("get_schema", {"table_names": ["hidden"]})["ok"]
    assert not registry.execute("lookup_term", {"term": "营收"})["ok"]
    assert not registry.execute("probe_values", dict(table_name="sales", column="secret", keyword="a"))["ok"]
    executor.assert_not_called()

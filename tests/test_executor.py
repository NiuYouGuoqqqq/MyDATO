import os
import sqlite3
from unittest.mock import MagicMock

import pytest

from data_agent.catalog.metrics import load_metrics
from data_agent.config import DatabaseSettings
from data_agent.query import connection
from data_agent.query.executor import execute_sql
from data_agent.query.sql_guard import SQLValidationError, validate_sql


def revenue_query():
    metric = load_metrics()["revenue"]
    return f"SELECT {metric.expression} AS revenue FROM {metric.table} WHERE {metric.filter}"


def test_revenue_on_sample_orders():
    db = sqlite3.connect(":memory:")
    try:
        db.executescript("""
            CREATE TABLE orders (id INTEGER, amount INTEGER, status TEXT, paid_at TEXT);
            INSERT INTO orders VALUES (1, 10000, 'paid', NULL),
                                      (2, 2500, 'paid', NULL),
                                      (3, 999, 'cancelled', NULL);
        """)
        assert db.execute(validate_sql(revenue_query())).fetchall() == [(12500,)]
    finally:
        db.close()


@pytest.fixture
def client(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(connection.pymysql, "connect", connect)
    settings = DatabaseSettings(user="reader", password="test", database="demo",
                                max_rows=10, timeout_seconds=3)
    from data_agent.catalog.mysql import Snapshot, Table
    from data_agent.catalog.schema import TABLES
    snapshot = Snapshot({"orders": Table("", {c: {} for c in TABLES["orders"]})}, {})
    monkeypatch.setattr(settings.catalog, "get", lambda: snapshot)
    return settings, connect


def test_before_connect(client):
    settings, connect = client
    with pytest.raises(SQLValidationError):
        execute_sql("DELETE FROM orders", settings)
    connect.assert_not_called()


def test_readonly_execution(client):
    settings, connect = client
    db = connect.return_value.__enter__.return_value
    cursor = db.cursor.return_value.__enter__.return_value
    cursor.description = [("revenue",)]
    cursor.fetchmany.return_value = [(12500,)]
    result = execute_sql(revenue_query(), settings)
    assert result.model_dump(include={"columns", "rows", "row_count"}) == {
        "columns": ["revenue"], "rows": [{"revenue": 12500}], "row_count": 1,
    }
    setup, begin, query = cursor.execute.call_args_list
    assert setup.args == ("SET SESSION MAX_EXECUTION_TIME = %s", (3000,))
    assert begin.args == ("START TRANSACTION READ ONLY",)
    assert query.args[0] == result.executed_sql == validate_sql(revenue_query(), 11)
    assert result.submitted_sql == revenue_query() and not result.truncated
    cursor.fetchmany.assert_called_once_with(11)
    connect.return_value.__exit__.assert_called_once()


def test_failure_closes_connection(client):
    settings, connect = client
    db = connect.return_value.__enter__.return_value
    db.cursor.return_value.__enter__.return_value.execute.side_effect = [None, None, TimeoutError]
    with pytest.raises(TimeoutError):
        execute_sql(revenue_query(), settings)
    connect.return_value.__exit__.assert_called_once()


@pytest.mark.skipif(os.getenv("DATA_AGENT_TEST_MYSQL") != "1", reason="requires MySQL")
def test_mysql():
    result = execute_sql("SELECT 1 AS ok", DatabaseSettings(_env_file=".env"))
    assert result.rows == [{"ok": 1}]

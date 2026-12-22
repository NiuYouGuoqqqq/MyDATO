import pytest

from data_agent.query.sql_guard import SQLValidationError, validate_sql


@pytest.mark.parametrize("sql", [
    "", "SELECT FROM orders", "SELECT (", "DELETE FROM orders",
    "UPDATE orders SET amount = 1", "DROP TABLE orders",
    "SELECT id FROM orders; SELECT amount FROM orders",
    "SELECT * FROM users", "SELECT id FROM other.orders",
    "SELECT password FROM orders", "SELECT o.password FROM orders o",
    "WITH t AS (SELECT id FROM users) SELECT * FROM t",
    "WITH t AS (SELECT id FROM orders) SELECT amount FROM t",
    "SELECT amount FROM orders HAVING password = 1",
    "SELECT id FROM orders WHERE id IN (SELECT id FROM users)",
    "SELECT SLEEP(1)", "SELECT LOAD_FILE('x')", "SELECT @@version",
    "SELECT id INTO OUTFILE 'x' FROM orders", "SELECT id FROM orders FOR UPDATE",
    "SELECT /*+ MAX_EXECUTION_TIME(999999) */ id FROM orders",
    "SELECT id FROM orders LIMIT -1", "SELECT id FROM orders LIMIT 1+2",
    "SELECT a.id FROM orders a CROSS JOIN orders b",
])
def test_reject(sql):
    with pytest.raises(SQLValidationError):
        validate_sql(sql)


@pytest.mark.parametrize(("suffix", "expected"), [
    ("", "LIMIT 10"), (" LIMIT 0", "LIMIT 0"), (" LIMIT 2", "LIMIT 2"),
    (" LIMIT 999 OFFSET 3", "LIMIT 10 OFFSET 3"),
])
def test_limit(suffix, expected):
    assert validate_sql("SELECT id FROM orders" + suffix, 10).endswith(expected)


def test_expand_star_and_resolve_cte():
    sql = validate_sql("WITH t AS (SELECT * FROM orders) SELECT t.amount FROM t")
    assert "*" not in sql and "`t`.`amount`" in sql
    assert "COUNT(*)" in validate_sql("SELECT COUNT(*) FROM orders")


def test_aggregate_alias():
    sql = validate_sql("SELECT status, COUNT(*) AS n FROM orders GROUP BY status HAVING n > 1 ORDER BY n")
    assert "HAVING" in sql and "ORDER BY" in sql

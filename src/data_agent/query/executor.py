from time import perf_counter
from typing import Any

import sqlglot
from pydantic import BaseModel, computed_field

from data_agent.config import DatabaseSettings
from .connection import readonly_connection
from .sql_guard import SQLValidationError, validate_sql


class QueryResult(BaseModel):
    columns: list[str]
    rows: list[dict[str, Any]]
    submitted_sql: str | None = None
    executed_sql: str | None = None
    truncated: bool = False
    elapsed_ms: float | None = None

    @computed_field
    @property
    def row_count(self) -> int:
        return len(self.rows)


def bounded_sql(sql: str, max_rows: int, settings=None) -> tuple[str, int]:
    checked = validate_sql(sql, max_rows, settings=settings)
    tree = sqlglot.parse_one(checked, read="mysql")
    limit = int(tree.args["limit"].expression.this)
    # Fetch one sentinel row within the application's bounded result policy.
    if limit:
        checked = tree.limit(limit + 1).sql(dialect="mysql")
    return checked, limit


def read_result(cursor, sql: str, checked: str, limit: int) -> QueryResult:
    start = perf_counter()
    cursor.execute(checked)
    columns = [field[0] for field in cursor.description]
    if len(set(columns)) != len(columns):
        raise SQLValidationError("查询结果列名重复，请使用 AS 指定不同的别名")
    rows = cursor.fetchmany(limit + 1)
    return QueryResult(columns=columns,
                       rows=[dict(zip(columns, row, strict=True)) for row in rows[:limit]],
                       submitted_sql=sql, executed_sql=checked, truncated=len(rows) > limit,
                       elapsed_ms=round((perf_counter()-start)*1000, 3))


def execute_sql(sql: str, settings: DatabaseSettings | None = None) -> QueryResult:
    settings = settings or DatabaseSettings()
    checked, limit = bounded_sql(sql, settings.max_rows, settings)
    with readonly_connection(settings) as connection, connection.cursor() as cursor:
        return read_result(cursor, sql, checked, limit)

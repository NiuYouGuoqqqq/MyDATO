"""Metadata scoped to one MySQL configuration. Never fall back to sample tables."""
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING

from data_agent.query.connection import readonly_connection
from .metrics import Metric, load_metrics

if TYPE_CHECKING:
    from data_agent.config import DatabaseSettings


@dataclass
class Table:
    comment: str
    fields: dict[str, dict] = field(default_factory=dict)
    foreign_keys: list[dict] = field(default_factory=list)


@dataclass
class Snapshot:
    tables: dict[str, Table]
    metrics: dict[str, Metric]

    @property
    def columns(self) -> dict[str, set[str]]:
        return {name: set(table.fields) for name, table in self.tables.items()}


_COLUMNS = """
SELECT c.TABLE_NAME, t.TABLE_COMMENT, c.COLUMN_NAME, c.COLUMN_TYPE,
       c.IS_NULLABLE, c.COLUMN_KEY, c.COLUMN_COMMENT
FROM information_schema.COLUMNS c
JOIN information_schema.TABLES t
  ON t.TABLE_SCHEMA = c.TABLE_SCHEMA AND t.TABLE_NAME = c.TABLE_NAME
WHERE c.TABLE_SCHEMA = DATABASE() AND c.TABLE_NAME IN %s
ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION
"""

_KEYS = """
SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
FROM information_schema.KEY_COLUMN_USAGE
WHERE TABLE_SCHEMA = DATABASE() AND REFERENCED_TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN %s
ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION
"""


def load_snapshot(settings: "DatabaseSettings") -> Snapshot:
    from data_agent.query.sql_guard import SQLValidationError, validate_sql

    allowed = settings.allowed_columns
    tables: dict[str, Table] = {}
    if not allowed:
        return Snapshot({}, {})
    params = (tuple(allowed),)
    with readonly_connection(settings) as db, db.cursor() as cursor:
        cursor.execute(_COLUMNS, params)
        for name, comment, col, dtype, nullable, key, note in cursor.fetchall():
            if col not in allowed.get(name, ()):
                continue
            table = tables.setdefault(name, Table(comment))
            table.fields[col] = dict(type=dtype, nullable=nullable == "YES",
                                     primary_key=key == "PRI", comment=note)
        cursor.execute(_KEYS, params)
        for name, col, target, ref in cursor.fetchall():
            if (name in tables and col in tables[name].fields
                    and target in tables and ref in tables[target].fields):
                tables[name].foreign_keys.append(
                    dict(column=col, referenced_table=target, referenced_column=ref)
                )

    snapshot = Snapshot(tables, {})
    columns = snapshot.columns
    for name, metric in load_metrics().items():
        if metric.time_field not in columns.get(metric.table, ()):
            continue
        try:
            validate_sql(f"SELECT {metric.expression} FROM `{metric.table}` WHERE {metric.filter}",
                         tables=columns)
        except SQLValidationError:
            continue
        snapshot.metrics[name] = metric
    return snapshot


class MySQLCatalog:
    def __init__(self, settings: "DatabaseSettings"):
        self.settings = settings
        self._lock = Lock()
        self._snapshot: Snapshot | None = None
        self._expires = 0.0

    def get(self, *, refresh: bool = False) -> Snapshot:
        with self._lock:
            if refresh or self._snapshot is None or monotonic() >= self._expires:
                self._snapshot = None
                self._snapshot = load_snapshot(self.settings)
                self._expires = monotonic() + self.settings.catalog_ttl_seconds
            return self._snapshot

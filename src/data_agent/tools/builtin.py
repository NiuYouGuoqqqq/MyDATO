import os
from collections.abc import Callable
from functools import partial

import sqlite3

import pymysql
import sqlglot
from pydantic import Field
from sqlglot.errors import SqlglotError

from data_agent.analysis.periods import period
from data_agent.query.semantics import validate_metric
from data_agent.reporting.evidence import current_report

from data_agent.access import ScopedDatabase
from data_agent.config import DatabaseSettings
from data_agent.catalog.glossary import lookup_term
from data_agent.catalog.mschema import render_schema
from data_agent.query.probe import candidates, probe_sql
from data_agent.catalog.metrics import load_metrics
from data_agent.catalog.schema import TABLES
from data_agent.query.executor import QueryResult, execute_sql
from data_agent.query.sql_guard import SQLValidationError

from .base import Tool, ToolArgs, ToolError
from .registry import ToolRegistry


class TableArgs(ToolArgs):
    table_name: str = Field(min_length=1, description="list_tables 返回的表名，如 orders")


class SchemaArgs(ToolArgs):
    table_names: list[str] | None = Field(default=None, min_length=1, max_length=10, description="省略时仅返回授权表和字段索引")


class TermArgs(ToolArgs):
    term: str = Field(min_length=1, max_length=100, description="单个业务术语，如销售额")


class ProbeArgs(TableArgs):
    column: str = Field(min_length=1, description="已确认的枚举字段名")
    keyword: str = Field(min_length=1, max_length=80, description="候选值片段，不含 % 或 _")


class MetricArgs(ToolArgs):
    metric_name: str = Field(min_length=1, description="指标标识，如 revenue")


class SQLArgs(ToolArgs):
    metric_name: str | None = Field(default=None, description="标准指标标识，如 revenue")
    period_text: str | None = Field(default=None, description="指标统计周期，如 2026年第一季度")
    sql: str = Field(min_length=1, description="单条只读 MySQL SELECT 或 WITH ... SELECT")


def build_registry(executor: Callable[[str], QueryResult] | None = None, *,
                   settings: DatabaseSettings | None = None) -> ToolRegistry:
    if executor is None:
        if settings is None and os.getenv("DATA_AGENT_DB_DATABASE"):
            settings = DatabaseSettings()
        executor = partial(execute_sql, settings=settings)

    def list_tables() -> dict:
        if settings is None:
            return {"tables": sorted(TABLES)}
        tables = settings.catalog.get().tables
        return {"tables": sorted(tables),
                "comments": {name: t.comment for name, t in tables.items()}}

    def describe_table(table_name: str) -> dict:
        if settings is None:
            if table_name in TABLES:
                return {"table": table_name, "columns": sorted(TABLES[table_name])}
        else:
            table = settings.catalog.get().tables.get(table_name)
            if table:
                return {"table": table_name, "columns": list(table.fields),
                        "comment": table.comment, "fields": table.fields,
                        "foreign_keys": table.foreign_keys}
        raise ToolError("unknown_table", "表不可用，请调用 list_tables 查看允许访问的表")

    def get_schema(table_names=None):
        if table_names is None:
            columns = settings.catalog.get().columns if settings else TABLES
            return {"index": {table: sorted(fields) for table, fields in columns.items()}}
        tables = [describe_table(name) for name in dict.fromkeys(table_names)]
        return {"schema": render_schema(settings.database if settings else "sample", tables)}

    def resolve_term(term):
        metrics = settings.catalog.get().metrics if settings else load_metrics()
        match = lookup_term(term, metrics)
        if not match:
            raise ToolError("unknown_term", "未匹配到可用指标，请向用户确认口径")
        return match

    def probe_values(table_name, column, keyword):
        columns = settings.catalog.get().columns if settings else TABLES
        try:
            sql = probe_sql(table_name, column, keyword, columns)
        except SQLValidationError as exc:
            raise ToolError("invalid_probe", str(exc)) from exc
        report = current_report.get()
        if report is not None:
            if sql in report.probes:
                raise ToolError("duplicate_probe", "本轮已探查该条件，请复用结果")
            if len(report.probes) >= 3:
                raise ToolError("probe_limit", "探查已达三次，请根据已有结果判断或澄清")
            report.probes.add(sql)
        return candidates(query_sql(sql))

    def get_metric(metric_name: str) -> dict:
        metrics = settings.catalog.get().metrics if settings else load_metrics()
        if metric_name not in metrics:
            raise ToolError("unknown_metric", f"未知指标，可用指标为 {', '.join(sorted(metrics))}")
        return {"name": metric_name, **metrics[metric_name].model_dump()}

    def query_sql(sql: str, metric_name=None, period_text=None) -> dict:
        report = current_report.get()
        fingerprint = sql
        try:
            tree = sqlglot.parse_one(sql, read="mysql")
            fingerprint = tree.sql(dialect="mysql", comments=False)
            if report and fingerprint in report.failed_sql:
                raise SQLValidationError("本轮该 SQL 已失败，请修改语句后重试")
            window = period(period_text) if period_text else None
            validate_metric(tree, metric_name, window, report.question if report else "")
            return executor(sql).model_dump(mode="json")
        except (SQLValidationError, SqlglotError, RecursionError, ValueError, OverflowError) as exc:
            if report:
                report.failed_sql.add(fingerprint)
            reason = str(exc) if isinstance(exc, SQLValidationError) else "请检查 SQL 语法和统计周期"
            raise ToolError("sql_rejected", reason) from exc
        except (pymysql.MySQLError, sqlite3.Error) as exc:
            code = exc.args[0] if exc.args else None
            if code in (1054, 1064, 1055, 1146, 1052) or isinstance(exc, sqlite3.OperationalError):
                if report:
                    report.failed_sql.add(fingerprint)
                if settings and code in (1054, 1146):
                    settings.catalog.get(refresh=True)
                raise ToolError("sql_rejected", "字段、表、分组或语法错误，请重新查看表结构并修改 SQL") from exc
            if code in (2006, 2013):
                # Retry a lost connection only once, through the same guarded path.
                return executor(sql).model_dump(mode="json")
            raise ToolError("execution_failed", "数据库拒绝查询或执行超时，已停止") from exc

    from data_agent.analysis.tools import register_analysis

    from .todo import TODO_WRITE

    registry = ToolRegistry()
    registry.register(TODO_WRITE)
    registry.register(Tool("list_tables", "列出允许查询的业务表", ToolArgs, list_tables))
    registry.register(Tool("describe_table", "查看允许查询的字段及可用的类型、主键、注释和外键信息", TableArgs, describe_table))
    registry.register(Tool("get_metric", "获取指标定义、聚合表达式、时间字段和过滤条件", MetricArgs, get_metric))
    registry.register(Tool("get_schema", "读取指定表的 M-Schema，含字段与外键", SchemaArgs, get_schema))
    registry.register(Tool("lookup_term", "精确匹配业务术语并返回指标及 SQL 口径", TermArgs, resolve_term))
    registry.register(Tool("probe_values", "按片段探查单列真实取值，最多十个，供消歧使用", ProbeArgs, probe_values))
    register_analysis(registry)
    capabilities = "支持带 ON 的 INNER/LEFT/RIGHT JOIN 和 UNION" if isinstance(settings, ScopedDatabase) else "仅限单表，不支持 JOIN 和 UNION"
    registry.register(Tool("query_sql", "执行受限只读查询，" + capabilities, SQLArgs, query_sql))
    return registry

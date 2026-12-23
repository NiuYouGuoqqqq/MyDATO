"""Compile a restricted MySQL SELECT into a bounded, catalog-qualified query."""
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from data_agent.access import ScopedDatabase
from .row_policy import rewrite_sources
from data_agent.catalog.schema import TABLES
from data_agent.config import DatabaseSettings


class SQLValidationError(ValueError):
    pass


# Fail closed on unknown functions, locking clauses, output targets and variables.
_ALLOWED = frozenset("""
select from table identifier column alias tablealias star literal null boolean
where eq neq gt gte lt lte and or not in between is like lower paren
sum count avg min max distinct add sub mul div neg round coalesce
group having order ordered limit offset with cte subquery
""".split())


def validate_sql(sql: str, max_rows: int = 100, *,
                 settings: DatabaseSettings | None = None,
                 tables: dict[str, set[str]] | None = None) -> str:
    if type(max_rows) is not int or not 1 <= max_rows <= 10000:
        raise ValueError("max_rows 必须在 1 到 10000 之间")
    try:
        scoped = isinstance(settings, ScopedDatabase)
        allowed = _ALLOWED | {"join", "union"} if scoped else _ALLOWED
        statements = sqlglot.parse(sql, read="mysql")
        if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.Union) if scoped else exp.Select):
            raise SQLValidationError("仅允许单条 SELECT 或 WITH ... SELECT")
        tree = statements[0]
        for node in tree.walk():
            if node.key not in allowed or node.comments:
                raise SQLValidationError(f"不支持的 SQL 结构或注释: {node.key}")
            if isinstance(node, exp.Join) and (
                not node.args.get("on") or node.kind not in ("", "INNER", "OUTER")
                or node.side not in ("", "LEFT", "RIGHT") or node.method
            ):
                raise SQLValidationError("仅支持带 ON 的内连接和左右外连接")
            if isinstance(node, exp.Select) and not node.expressions:
                raise SQLValidationError("SELECT 缺少查询字段")
            if isinstance(node, exp.Select) and node.args.get("operation_modifiers"):
                raise SQLValidationError("不允许 SELECT 执行选项")
            if isinstance(node, exp.With) and node.args.get("recursive"):
                raise SQLValidationError("不支持递归 CTE")
            if isinstance(node, (exp.Table, exp.Column)) and (node.db or node.catalog):
                raise SQLValidationError("不允许跨库访问")
            if isinstance(node, (exp.Limit, exp.Offset)):
                if not isinstance(node.expression, exp.Literal) or not node.expression.is_int:
                    raise SQLValidationError("LIMIT 和 OFFSET 必须是非负整数")

        if settings is not None:
            catalog = settings.catalog.get()
            tables = catalog.columns
        elif tables is None:
            tables = TABLES
        # Resolve CTE aliases in their own scopes before checking physical tables.
        for scope in traverse_scope(tree):
            for _, source in scope.selected_sources.values():
                if isinstance(source, exp.Table) and source.name not in tables:
                    raise SQLValidationError(f"未授权的表: {source.name}")

        schema = {t: {c: "UNKNOWN" for c in sorted(cols)} for t, cols in tables.items()}
        tree = qualify(tree, dialect="mysql", schema=schema)
        # MySQL permits output aliases in HAVING and ORDER BY. qualify may
        # leave these references unresolved, including unknown column names.
        for column in tree.find_all(exp.Column):
            query = column.find_ancestor(exp.Select, exp.Union)
            if not column.table and (
                query is None or column.name not in query.named_selects
            ):
                raise SQLValidationError(f"无法确定字段来源: {column.name}")
        # Wildcards must have expanded to catalog columns, except COUNT(*).
        if any(not isinstance(star.parent, exp.Count) for star in tree.find_all(exp.Star)):
            raise SQLValidationError("无法确定通配符对应的字段")
        if scoped:
            try:
                rewrite_sources(tree, catalog, settings.grants)
            except ValueError as exc:
                raise SQLValidationError(str(exc)) from exc
        limit = tree.args.get("limit")
        if limit is None or int(limit.expression.this) > max_rows:
            tree = tree.limit(max_rows)
        return tree.sql(dialect="mysql", comments=False, unsupported_level=sqlglot.ErrorLevel.RAISE)
    except (SqlglotError, RecursionError) as exc:
        raise SQLValidationError(f"SQL 解析或字段校验失败: {exc}") from exc

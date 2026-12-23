"""Conservative checks for standard metrics on a single physical table."""
import re

import sqlglot
from sqlglot import exp

from data_agent.analysis.periods import period
from data_agent.catalog.metrics import load_metrics
from .sql_guard import SQLValidationError


def canonical(node):
    node = node.copy()
    for column in node.find_all(exp.Column):
        column.set("table", None)
    for identifier in node.find_all(exp.Identifier):
        identifier.set("quoted", False)
    return node.sql(dialect="mysql")


def conjuncts(node):
    node = node.unnest()
    if isinstance(node, exp.And):
        yield from conjuncts(node.left)
        yield from conjuncts(node.right)
    else:
        yield node


def validate_metric(tree: exp.Expression, metric_name: str | None = None, window=None,
                    question: str = "") -> None:
    if not isinstance(tree, (exp.Select, exp.Union)):
        raise SQLValidationError("只允许 SELECT")
    projections = {p.alias_or_name.lower(): p.unalias() for p in tree.selects}
    sums = [s for s in tree.find_all(exp.Sum) if any(c.name == "amount" for c in s.find_all(exp.Column))]
    if not metric_name and ("revenue" in projections or "营收" in projections or
                            (sums and re.search("营收|销售额|已支付|收入|revenue", question, re.I))):
        metric_name = "revenue"
    if not metric_name:
        return
    metric = load_metrics().get(metric_name)
    if not metric:
        raise SQLValidationError("未定义该指标，请确认业务口径")
    tables = list(tree.find_all(exp.Table))
    if len(tables) != 1 or tables[0].name != metric.table or len(list(tree.find_all(exp.Select))) != 1:
        raise SQLValidationError(f"{metric_name} 需直接查询 {metric.table} 单表")
    expected = canonical(sqlglot.parse_one(metric.expression, read="mysql"))
    if expected not in [canonical(p.unalias()) for p in tree.selects]:
        raise SQLValidationError(f"指标表达式应为 {metric.expression}")
    for alias in (metric_name, "营收"):
        if alias in projections and canonical(projections[alias]) != expected:
            raise SQLValidationError("指标别名与表达式不符")
    where = tree.args.get("where")
    predicates = list(conjuncts(where.this)) if where else []
    required = sqlglot.parse_one(metric.filter, read="mysql")
    missing = {canonical(p) for p in conjuncts(required)} - {canonical(p) for p in predicates}
    if missing:
        raise SQLValidationError(f"请使用 AND 明确限定 {metric.filter}")
    for c in tree.find_all(exp.Column):
        if c.name.endswith("_at") and c.name != metric.time_field:
            raise SQLValidationError(f"请使用指标时间字段 {metric.time_field}")
    if not window:
        # Infer only a single, unambiguous calendar month or quarter.
        compact = re.sub(r"\s+", "", question)
        match = re.search(r"\d{4}年(?:\d{1,2}月|第?[一二三四1234]季度)", compact)
        if match and not re.search(r"年|月|季度|日|同比|环比|对比|比较|趋势|以来|至今|周|天", 
                                   compact[:match.start()] + compact[match.end():]):
            window = period(match[0])
    if window:
        for op, bound in zip((exp.GTE, exp.LT), window):
            if not any(isinstance(p, op) and isinstance(p.left, exp.Column)
                       and p.left.name == metric.time_field and isinstance(p.right, exp.Literal)
                       and p.right.this == str(bound) for p in predicates):
                raise SQLValidationError(f"请使用 {metric.time_field} >= '{window[0]}' AND {metric.time_field} < '{window[1]}'")

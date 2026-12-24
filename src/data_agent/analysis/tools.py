from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
from typing import Literal

import sqlglot
from sqlglot import exp
from pydantic import Field

from data_agent.reporting.evidence import current_report
from data_agent.tools.base import Tool, ToolArgs, ToolError
from .charts import ChartArgs, charts
from .periods import period


class PeriodArgs(ToolArgs):
    text: str = Field(description="如 2026年第一季度、2026年2月、本月、上周、最近30天")
    anchor: str | None = Field(default=None, description="用户明确给定的基准日 YYYY-MM-DD，默认上海今天")


def time_range(text, anchor=None):
    try:
        start, end = period(text, date.fromisoformat(anchor) if anchor else None)
        return {"start": str(start), "end_exclusive": str(end)}
    except (ValueError, OverflowError) as exc:
        raise ToolError("invalid_period", "日期无效或范围不明确，请指定明确年月、季度或相对周期") from exc


class Calculation(ToolArgs):
    operation: Literal["difference", "growth_rate", "share", "ratio", "weighted_average"]
    source: str = Field(description="分子或当前值，格式 E1.列名")
    other: str = Field(description="分母或基准值，格式 E2.列名；加权平均为同表权重列")


class GroupShare(ToolArgs):
    source: str = Field(description="完整分组查询证据编号，如 E2")
    dimension: str = Field(description="分组维度列名")
    measure: str = Field(description="可加的 SUM 或 COUNT 结果列名")


class Breakdown(ToolArgs):
    baseline: str = Field(description="基期查询证据编号，如 E1")
    current: str = Field(description="本期查询证据编号，如 E2")
    mode: Literal["additive", "product", "ratio"]
    first: str = Field(description="加法分组维度列，乘法因子A或比值分子列")
    second: str = Field(description="加法可加指标列，乘法因子B或比值分母列")


def rows(key, additive_column=None):
    report = current_report.get()
    item = report.evidence.get(key) if report else None
    if not item or item["tool"] != "query_sql":
        raise ToolError("invalid_evidence", "只能引用本轮成功的查询证据")
    data = item["data"]
    if not data["rows"] or data.get("truncated"):
        raise ToolError("invalid_evidence", "数据为空或被截断，请先获取完整聚合结果")
    if sql := data.get("submitted_sql"):
        tree = sqlglot.parse_one(sql, read="mysql")
        if tree.find(exp.Offset):
            raise ToolError("invalid_evidence", "分页数据无法证明结果完整")
        if additive_column:
            for projection in tree.selects:
                if projection.alias_or_name == additive_column:
                    value = projection.unalias()
                    if not isinstance(value, (exp.Sum, exp.Count)) or value.find(exp.Distinct):
                        raise ToolError("invalid_evidence", "加法分解仅支持普通 SUM 或 COUNT")
    return data["rows"]


def number(value):
    try:
        n = Decimal(str(value))
        if n.is_finite() and abs(n.adjusted()) < 100:
            return n
    except DecimalException:
        pass
    raise ToolError("invalid_number", "需要有限数值，不能使用 NULL 或非数字")


def rounded(n):
    with localcontext() as ctx:
        ctx.prec = max(28, n.adjusted() + 4)
        return str(n.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def divide(a, b):
    if b == 0:
        raise ToolError("zero_denominator", "分母为 0，无法计算")
    return a/b


def calculate(operation, source, other):
    a, _, x = source.partition(".")
    b, _, y = other.partition(".")
    left, right = rows(a), rows(b)
    if operation == "weighted_average":
        if a != b:
            raise ToolError("invalid_evidence", "权重和值需来自同一次查询")
        values = [(number(row.get(x)), number(row.get(y))) for row in left]
        value = divide(sum(v*w for v,w in values), sum(w for _,w in values))
    else:
        if len(left) != 1 or len(right) != 1:
            raise ToolError("invalid_evidence", "请先按口径得到单行汇总")
        u, v = number(left[0].get(x)), number(right[0].get(y))
        if operation == "difference":
            value = u-v
        elif operation == "growth_rate":
            value = divide(u-v, v)*100
        elif operation == "share":
            value = divide(u, v)*100
        else:
            value = divide(u, v)
    return {"operation": operation, "value": rounded(value), "inputs": [source, other],
            "unit": "%" if operation in ("growth_rate", "share") else ""}


def grouped(records, dimension, measure):
    result = {}
    for row in records:
        key = row.get(dimension)
        if key is None or str(key) in result:
            raise ToolError("invalid_dimension", "维度键缺失或重复，请先分组汇总")
        result[str(key)] = number(row.get(measure))
    return result


def group_share(source, dimension, measure):
    values = grouped(rows(source, measure), dimension, measure)
    if any(value < 0 for value in values.values()):
        raise ToolError("invalid_number", "构成占比要求分组值非负")
    total = sum(values.values())
    return {"source": source, "total": rounded(total), "unit": "%",
            "parts": [{"name": name, "percent": rounded(divide(value, total) * 100)}
                      for name, value in values.items()]}


def contribution(baseline, current, mode, first, second):
    measure = second if mode == "additive" else None
    before, after = rows(baseline, measure), rows(current, measure)
    if first == second:
        raise ToolError("invalid_dimension", "请选择两个不同的列")
    if mode == "additive":
        left, right = grouped(before, first, second), grouped(after, first, second)
        parts = {k: right.get(k, 0)-left.get(k, 0) for k in sorted(left.keys() | right.keys())}
        delta = sum(right.values())-sum(left.values())
    else:
        if len(before) != 1 or len(after) != 1:
            raise ToolError("invalid_evidence", "因子分解要求每期一行")
        a,b = number(before[0].get(first)), number(before[0].get(second))
        c,d = number(after[0].get(first)), number(after[0].get(second))
        f = divide if mode == "ratio" else lambda u,v: u*v
        delta = f(c,d)-f(a,b)
        # Average over both replacement orders (two-factor Shapley decomposition).
        impact = ((f(c,b)-f(a,b)) + (f(c,d)-f(a,d)))/2
        parts = {first: impact, second: delta-impact}
    return {"delta": rounded(delta), "sources": [baseline, current], "mode": mode,
            "parts": [{"name": k, "change": str(v),
                       "percent": rounded(v/delta*100) if delta else None}
                      for k,v in sorted(parts.items(), key=lambda p: -abs(p[1]))],
            "residual": str(delta-sum(parts.values())),
            "assumption": "缺失分组按零计算，需确认两期完整且指标可加" if mode == "additive" else "两种替换顺序等权平均"}


def register_analysis(registry):
    registry.register(Tool("charts", "基于本轮查询证据指定网页折线、柱状、饼图或散点图", ChartArgs, charts))
    registry.register(Tool("time_range", "解析自然周期，返回左闭右开日期", PeriodArgs, time_range))
    registry.register(Tool("group_share", "对完整、互斥的多行分组汇总计算各组百分比，自动求总额", GroupShare, group_share))
    registry.register(Tool("calculate", "根据查询证据计算差值、增长率、单行占比、比值或加权平均", Calculation, calculate))
    registry.register(Tool("contribution", "基于两期完整查询做加法维度、乘法或比值因子分解", Breakdown, contribution))

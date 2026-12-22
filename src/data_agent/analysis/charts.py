"""Bind a chart to actual query columns. The browser renders the SVG."""
from math import isfinite
from typing import Literal

from pydantic import Field

from data_agent.reporting.evidence import current_report
from data_agent.tools.base import ToolArgs, ToolError


class ChartArgs(ToolArgs):
    source: str = Field(pattern=r"^E[1-9]\d*$", description="本轮 query_sql 证据编号")
    kind: Literal["line", "bar", "pie", "scatter"]
    x: str = Field(min_length=1, description="维度或时间列，散点图为数值列")
    y: str = Field(min_length=1, description="数值列的实际列名")
    title: str = Field(min_length=1, max_length=64, description="图表中文标题")


def chart_number(value):
    try:
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            if isinstance(value, str) and "_" in value:
                raise ValueError
            number = float(value)
            if isfinite(number) and (number == 0 or 1e-100 <= abs(number) <= 1e100):
                return number
    except (ValueError, OverflowError):
        pass
    raise ToolError("invalid_chart", "数值列包含空值、非数值或超出绘图范围的值")


def charts(source, kind, x, y, title):
    report = current_report.get()
    item = report.evidence.get(source) if report else None
    if not item or item["tool"] != "query_sql":
        raise ToolError("invalid_evidence", "请选择本轮已成功执行的查询")
    data = item["data"]
    rows = data["rows"]
    if not 2 <= len(rows) <= 500:
        raise ToolError("invalid_chart", "请先查询 2 至 500 行数据，必要时先分组汇总")
    if x == y or any(row.get(x) is None or y not in row for row in rows):
        raise ToolError("invalid_chart", "请选择两个不同的有效列，横轴不能为空")
    values = [chart_number(row[y]) for row in rows]
    if kind == "scatter":
        for row in rows:
            chart_number(row[x])
    if kind == "pie":
        labels = {str(row[x]).strip() for row in rows}
        if (data.get("truncated") or len(rows) > 10 or len(labels) != len(rows)
                or "" in labels or min(values) < 0 or max(values) == 0):
            raise ToolError("invalid_chart", "饼图要求完整的 2 至 10 个唯一分组，数值非负且总和为正")
    return {"source": source, "kind": kind, "x": x, "y": y, "title": title}

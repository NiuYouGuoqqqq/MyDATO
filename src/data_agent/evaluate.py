"""Repeatable LangGraph/tool regression against the project's seeded MySQL database."""
import json
from decimal import Decimal

from .agent.runtime import Agent
from .config import DatabaseSettings
from .llm.client import Function, ToolCall, Turn
from .tools import build_registry


class FixtureModel:
    """Supply reproducible decisions. The query and analysis tools are real."""
    def chat(self, messages, tools):
        replies = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if any(not reply["ok"] for reply in replies):
            raise RuntimeError("评测工具失败，请检查案例库、权限及指标配置")

        def call(name, **args):
            return Turn(tool_calls=[ToolCall(id=str(len(replies)),
                function=Function(name=name, arguments=json.dumps(args)))])

        if not replies:
            return call("list_tables")
        if len(replies) == 1:
            return call("describe_table", table_name="orders")
        if len(replies) == 2:
            return call("get_metric", metric_name="revenue")
        index = len(replies)-3
        periods = [("2026年第一季度",1,4), ("2026年1月",1,2), ("2026年2月",2,3)]
        if index < 5:
            label, start, end = periods[index if index < 3 else index-2]
            grouped = index >= 3
            sql = ("SELECT " + ("region, " if grouped else "") +
                   "SUM(amount) AS revenue FROM orders WHERE status='paid' " +
                   f"AND paid_at >= '2026-{start:02d}-01' AND paid_at < '2026-{end:02d}-01'" +
                   (" GROUP BY region" if grouped else ""))
            return call("query_sql", sql=sql, metric_name="revenue", period_text=label)
        if index == 5:
            return call("calculate", operation="growth_rate", source="E3.revenue", other="E2.revenue")
        if index == 6:
            return call("contribution", mode="additive", baseline="E4", current="E5",
                        first="region", second="revenue")
        return Turn(content="已完成案例查询和拆解。")


def evaluate(settings):
    if settings.database != "dataagent_demo":
        raise ValueError("此评测仅适用于 dataagent_demo 案例库")
    report = Agent(FixtureModel(), build_registry(settings=settings), max_steps=12).run_report("营收评测")
    results = [e["data"] for e in report.evidence.values()]
    actual = [Decimal(r["rows"][0]["revenue"]) for r in results[:3]]
    actual.extend([Decimal(results[5]["value"]), Decimal(results[6]["delta"]), Decimal(results[6]["residual"])])
    expected = [35750, 12500, 8000, -36, -4500, 0]
    names = ["季度营收","1月营收","2月营收","环比%","变化金额","归因残差"]
    return {"passed": actual == expected, "results": dict(zip(names, map(str,actual))),
            "steps":report.steps, "tool_calls":report.tool_calls, "elapsed_ms":report.elapsed_ms}


if __name__ == "__main__":
    result = evaluate(DatabaseSettings(_env_file=".env"))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["passed"] else 1)

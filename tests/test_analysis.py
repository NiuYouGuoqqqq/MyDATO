import json
from datetime import date
from unittest.mock import Mock

import pymysql
import pytest

from data_agent.analysis.periods import period
from data_agent.analysis.tools import calculate, contribution
from data_agent.agent.runtime import Agent
from data_agent.llm.client import Function, ToolCall, Turn
from data_agent.query.executor import QueryResult
from data_agent.reporting.evidence import Report, current_report
from data_agent.tools import ToolError, build_registry


@pytest.mark.parametrize(("text","start","end"), [
    ("2024年2月","2024-02-01","2024-03-01"),
    ("2026年第四季度","2026-10-01","2027-01-01"),
    ("上季度","2025-10-01","2026-01-01"),
    ("上月","2025-12-01","2026-01-01"),
    ("最近3天","2025-12-31","2026-01-03"),
    ("最近3个月","2025-11-01","2026-02-01"),
    ("上周","2025-12-22","2025-12-29"),
])
def test_period(text,start,end):
    assert tuple(map(str,period(text,date(2026,1,2)))) == (start,end)


@pytest.mark.parametrize("sql",[
    "SELECT SUM(amount) AS revenue FROM orders",
    "SELECT SUM(amount) AS revenue FROM orders WHERE status='paid' OR id=3",
    "SELECT COUNT(*) AS revenue FROM orders WHERE status='paid'",
    "SELECT SUM(amount) AS revenue FROM orders WHERE status='paid' AND created_at>'2026-01-01'",
    "SELECT SUM(amount) AS revenue FROM orders WHERE status='paid' AND paid_at>='2026-01-01' AND paid_at<'2026-02-01'"
])
def test_metric_rejects(sql):
    executor = Mock()
    result = build_registry(executor).execute("query_sql", {"sql":sql,"metric_name":"revenue",
                                                            "period_text":"2026年第一季度"})
    assert result["error"]["code"] == "sql_rejected"
    executor.assert_not_called()


@pytest.fixture
def ledger():
    report = Report(question="测试")
    token = current_report.set(report)
    try:
        yield report
    finally:
        current_report.reset(token)


def test_metric_and_transient_recovery(ledger):
    executor = Mock(side_effect=[pymysql.OperationalError(2013,"lost"),
                                 QueryResult(columns=["revenue"],rows=[{"revenue":12}])])
    sql = "SELECT SUM(o.amount) AS revenue FROM orders o WHERE o.status='paid' AND o.paid_at>='2026-01-01' AND o.paid_at<'2026-04-01'"
    result = build_registry(executor).execute("query_sql", {"sql":sql,"period_text":"2026年第一季度"})
    assert result["data"]["evidence_id"] == "E1"
    assert executor.call_count == 2


def test_sql_failure_dedup(ledger):
    executor = Mock(side_effect=pymysql.ProgrammingError(1064,"internal"))
    registry = build_registry(executor)
    for query in ["select id from orders","SELECT   id FROM orders"]:
        result = registry.execute("query_sql", {"sql":query})
        assert result["error"]["code"] == "sql_rejected"
        assert "internal" not in str(result)
    executor.assert_called_once()


def test_math(ledger):
    for a,b in [(4,2),(6,3)]:
        ledger.record("query_sql", {"rows":[{"a":a,"b":b}]}, {})
    assert calculate("growth_rate","E2.a","E1.a")["value"]=="50.00"
    assert calculate("ratio","E1.a","E1.b")["value"]=="2.00"
    assert calculate("share","E1.b","E1.a")["value"]=="50.00"
    assert calculate("difference","E2.a","E1.a")["value"]=="2.00"
    assert contribution("E1","E2","product","a","b")["delta"]=="10.00"
    assert contribution("E1","E2","ratio","a","b")["delta"]=="0.00"
    ledger.record("query_sql", {"rows":[{"a":0,"b":None}]}, {})
    with pytest.raises(ToolError):
        calculate("ratio","E1.a","E3.a")
    with pytest.raises(ToolError):
        calculate("difference","E1.a","E3.b")


def test_additive(ledger):
    ledger.record("query_sql", {"rows":[{"area":"东","v":5,"w":1},{"area":"西","v":10,"w":3}]}, {})
    ledger.record("query_sql", {"rows":[{"area":"东","v":20}]}, {})
    result=contribution("E1","E2","additive","area","v")
    assert result["delta"]=="5.00" and result["residual"]=="0"
    assert calculate("weighted_average","E1.v","E1.w")["value"]=="8.75"
    ledger.evidence["E1"]["data"]["truncated"]=True
    with pytest.raises(ToolError):
        contribution("E1","E2","additive","area","v")


def test_report_links_calculation_to_query():
    model=Mock()
    def turn(name,args):
        return Turn(tool_calls=[ToolCall(id=name,function=Function(name=name,arguments=json.dumps(args)))])
    model.chat.side_effect=[
        turn("query_sql",{"sql":"SELECT COUNT(*) AS n, SUM(amount) AS revenue FROM orders WHERE status='paid'"}),
        turn("calculate",{"operation":"ratio","source":"E1.revenue","other":"E1.n"}),
        Turn(content="客单价为6250元 [E2]，未证实999元 [E8]"),
    ]
    executor=Mock(return_value=QueryResult(columns=["n","revenue"], rows=[{"n":2,"revenue":12500}]))
    report=Agent(model,build_registry(executor)).run_report("客单价",thread_id="test")
    assert report.evidence["E2"]["data"]["value"]=="6250.00"
    assert [entry["evidence_id"] for entry in report.trace] == ["E1", "E2"]
    assert all(entry["ok"] and entry["elapsed_ms"] >= 0 for entry in report.trace)
    assert report.steps==3 and report.tool_calls==2
    assert any("999" in warning for warning in report.warnings)
    assert "无对应证据 E8" in report.warnings
    assert "SELECT COUNT" in report.markdown()
    assert current_report.get() is None


def test_period_from_question(ledger):
    ledger.question = "2026 年第一季度营收多少？"
    executor = Mock()
    result = build_registry(executor).execute("query_sql", {
        "sql": "SELECT SUM(amount) AS revenue FROM orders WHERE status='paid'"
    })
    assert "2026-04-01" in result["error"]["message"]
    executor.assert_not_called()


@pytest.mark.parametrize("sql", [
    "SELECT region, COUNT(DISTINCT id) AS n FROM orders GROUP BY region",
    "SELECT region, SUM(amount) AS n FROM orders GROUP BY region LIMIT 5 OFFSET 5",
])
def test_reject_incomplete_or_nonadditive(ledger, sql):
    ledger.record("query_sql", {"submitted_sql": sql, "rows": [{"region": "东", "n": 2}]}, {})
    with pytest.raises(ToolError):
        contribution("E1", "E1", "additive", "region", "n")


def test_sql_preview():
    import sqlite3
    from contextlib import closing
    from data_agent.query.executor import bounded_sql, read_result

    sql = "SELECT id FROM orders ORDER BY id LIMIT 1"
    checked, limit = bounded_sql(sql, 100)
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("CREATE TABLE orders (id INTEGER); INSERT INTO orders VALUES (1),(2);")
        result = read_result(db.cursor(), sql, checked, limit)
    assert result.rows == [{"id": 1}] and result.truncated
    assert result.executed_sql.endswith("LIMIT 2")


def test_group_share_requires_complete_additive_groups(ledger):
    registry = build_registry()
    data = dict(rows=[dict(area="华东", amount=1), dict(area="华北", amount=3)],
                submitted_sql="SELECT area, SUM(amount) AS amount FROM orders GROUP BY area")
    key = ledger.record("query_sql", data, {})
    args = dict(source=key, dimension="area", measure="amount")
    result = registry.execute("group_share", args)["data"]
    assert [p["percent"] for p in result["parts"]] == ["25.00", "75.00"]
    assert ledger.evidence[result["evidence_id"]]["tool"] == "group_share"
    data["truncated"] = True
    assert not registry.execute("group_share", args)["ok"]
    data["truncated"] = False
    data["rows"] = [dict(area="华东", amount=0)]
    assert registry.execute("group_share", args)["error"]["code"] == "zero_denominator"
    data["submitted_sql"] = "SELECT area, AVG(amount) AS amount FROM orders GROUP BY area"
    assert registry.execute("group_share", args)["error"]["code"] == "invalid_evidence"

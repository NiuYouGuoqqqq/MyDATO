from contextlib import closing
from types import SimpleNamespace
import sqlite3

import pytest

from data_agent.evaluation.business import dataset, checks, Scores
from data_agent.evaluation.common import batch
from data_agent.evaluation.diagnose import lookup, overview
from data_agent.evaluation.report import pair
from data_agent.evaluation.sqlite_agent import describe, predict


def test_paired_report_and_resume(tmp_path):
    cases = [{"question_id": i} for i in range(3)]
    def run(c):
        return dict(status="correct", db_id="d")
    result = batch(tmp_path, {}, cases, run, 2)
    assert batch(tmp_path, {}, cases, None, 2) == result
    with pytest.raises(ValueError):
        batch(tmp_path, {"seed": 12}, cases, run, 1)
    base = dict(enumerate(result))
    target = {**base, 1: dict(status="sql_error", db_id="d")}
    assert pair(base, target)["退化"] == [1]
    assert pair(target, base)["修正"] == [1]
    with pytest.raises(ValueError):
        pair(base, {})


def test_business_rules():
    cases = dataset()
    assert len(set(r["question"] for r in cases)) == 100
    c = dict(cases[2], gold=[dict(value="7")])
    e = {"E1": dict(tool="query_sql", data=dict(rows=[dict(n=2, qty=7)],
                    submitted_sql="SELECT COUNT(*) AS n, SUM(quantity) AS qty FROM orders"))}
    assert checks(e, c)
    e["E1"]["data"]["submitted_sql"] = "SELECT COALESCE(SUM(quantity),0) AS qty FROM orders"
    assert not checks(e, c)
    assert checks(e, c, equivalent=True)
    assert not checks(e, {**c, "gold": [{"value": None}]}, equivalent=True)
    assert Scores(correctness=5, completeness=4, relevance=3, logic=4, reason="ok").total() == 4.2
    chart = dict(cases[20], gold=[dict(region="华东", value="2.00")])
    assert not checks(e, chart)
    e["E1"]["data"]["rows"] = [dict(r="华东", n=2)]
    e["E2"] = dict(tool="charts", data=dict(kind="bar", source="E1", x="r", y="n"))
    assert checks(e, chart)
    e["E1"]["data"]["truncated"] = True
    assert not checks(e, chart)


def test_sqlite_agent_and_trace():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("CREATE TABLE t(id INTEGER PRIMARY KEY);INSERT INTO t VALUES (3);")
        assert "Primary Key" in describe(db, "demo")
        class Fake:
            def __init__(self):
                self.calls = []
            def ask(self, messages, **kwargs):
                if not self.calls:
                    tool = SimpleNamespace(id="t", function=SimpleNamespace(arguments='{"sql":"SELECT id FROM t"}'))
                    tool.model_dump = lambda: dict(id="t", function=dict(name="probe"))
                    self.calls.append(dict(tools=[tool.model_dump()], output=""))
                    return SimpleNamespace(content="", tool_calls=[tool])
                assert messages[-1]["content"] == "[[3]]"
                return SimpleNamespace(content="SELECT id FROM t", tool_calls=[])
        meter = Fake()
        assert predict(meter, db, "demo", "id?", "", "agent") == "SELECT id FROM t"
        item = dict(trace=meter.calls)
        assert overview(item)[0]["tools"] == ["probe"]
        assert lookup(item, "trace_first_appear", "[[3]]") == 1
        assert lookup(item, "trace_sql", "t")["name"] == "probe"
        with pytest.raises(ValueError):
            lookup(item, "trace_round", "0")


def test_scenario_oracles():
    from decimal import Decimal
    from data_agent.evaluation.scenarios import dataset as scenarios, oracle

    cases = scenarios()
    assert len(cases) == 23
    assert len({c["question_id"] for c in cases}) == len(cases)
    assert len([c for c in cases if len(c["turns"]) > 1]) == 7
    result = oracle("growth", [[{"revenue": "100"}], [{"revenue": "75"}]])
    assert result["growth_pct"] == Decimal("-25")
    assert oracle("growth", [[{"revenue": None}], [{"revenue": "75"}]])["growth_pct"] is None
    result = oracle("attribution", [[dict(region="east", revenue="4")],
                                    [dict(region="west", revenue="3")]])
    assert result["regional_change"] == {"east": -4, "west": 3}
    assert result["delta"] == -1


def test_scenario_sessions_and_clarification(monkeypatch):
    from unittest.mock import Mock
    from data_agent.evaluation import business, scenario_run

    score = Scores(correctness=5, completeness=5, relevance=5, logic=5, reason="ok")
    monkeypatch.setattr(business, "judge_answer", Mock(return_value=score))
    turns = [
        dict(question="请分析这两个时段。", kind="clarify", gold={}),
        dict(question="一月和二月", kind="revenue", gold={"revenue": "75"}),
    ]
    reports = [
        dict(answer="请确认两个时段。", evidence={}, trace=[]),
        dict(answer="75 元", evidence={"E1": dict(tool="query_sql", data=dict(rows=[{"n": 75}]))}, trace=[]),
    ]
    agent = Mock()
    agent.run_report.side_effect = [Mock(model_dump=Mock(return_value=r)) for r in reports]
    monkeypatch.setattr(scenario_run, "Agent", Mock(return_value=agent))
    monkeypatch.setattr(scenario_run, "build_registry", Mock())
    record = scenario_run.evaluate(dict(category="clarification", turns=turns), None, None, "m", "j")
    assert record["status"] == "passed"
    assert [c.kwargs["thread_id"] for c in agent.run_report.call_args_list] == [record["run_id"]]*2
    assert business.judge_answer.call_args.args[1]["history"] == [
        dict(question=turns[0]["question"], answer=reports[0]["answer"])]
    assert not scenario_run.rules({**reports[0], "trace": [{"tool": "query_sql"}]}, turns[0])
    assert scenario_run.summarize([record])["turns"]["passed"] == 2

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
                assert kwargs["tool_choice"] == "auto"
                sql = "SELECT id FROM t WHERE id=3 GROUP BY id"
                if not self.calls:
                    import json
                    from data_agent.llm.client import Function, ToolCall, Turn
                    call = ToolCall(id="check-1", function=Function(name="verify", arguments=json.dumps({"sql": sql})))
                    self.calls.append(dict(tools=[call.model_dump()], output=None))
                    return Turn(tool_calls=[call])
                assert messages[-1]["role"] == "tool"
                assert "[[3]]" in messages[-1]["content"]
                self.calls.append(dict(tools=[], output=sql))
                return SimpleNamespace(content=sql, tool_calls=[])

        meter = Fake()
        assert predict(meter, db, "demo", "id?").endswith("GROUP BY id")
        item = dict(trace=meter.calls)
        assert overview(item)[0]["tools"] == ["verify"]
        assert lookup(item, "trace_first_appear", "[[3]]") == 1
        assert lookup(item, "trace_sql", "check-1")["name"] == "verify"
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


def test_top_n_requires_exact_ordered_prefix():
    from data_agent.evaluation.scenario_run import rules
    turn = dict(kind="ranking", gold=dict(regions=[
        dict(region="华北", revenue="10"), dict(region="西南", revenue="5")]))
    rows = [dict(area="华北", total=10), dict(area="西南", total=5)]
    data = dict(rows=rows, truncated=True)
    report = dict(evidence={"E1": dict(tool="query_sql", data=data)})
    assert rules(report, turn)
    data["rows"] = rows[::-1]
    assert not rules(report, turn)
    data["rows"] = rows[:1]
    assert not rules(report, turn)
    data["rows"] = rows + [dict(area="华南", total=1)]
    data["truncated"] = False
    assert rules(report, turn)
    rows[1]["total"] = 4
    assert not rules(report, turn)


@pytest.mark.parametrize("text", [
    "<｜｜DSML｜｜ calls> SELECT 1", "<||DSML|| invoke>", "SELECT 1; SELECT 2",
    "DELETE FROM t", "I'll call the tool", "", "SELECT 1 <tool_call>",
])
def test_sqlite_reject_non_answer(text):
    from data_agent.evaluation.sqlite_agent import valid_answer
    assert not valid_answer(text)
    assert valid_answer("WITH x AS (SELECT 1 AS n) SELECT n FROM x;")


def test_sqlite_final_turn_and_format_repair():
    class Meter:
        def __init__(self):
            self.calls = []

        def ask(self, messages, **options):
            assert options["tools"]
            text = "<｜｜DSML｜｜ calls>" if not self.calls else "SELECT 3"
            self.calls.append(dict(tools=[], output=text))
            return SimpleNamespace(content=text, tool_calls=[])

    meter = Meter()
    with closing(sqlite3.connect(":memory:")) as db:
        assert predict(meter, db, "demo", "number?") == "SELECT 3"
    assert len(meter.calls) == 2
    assert meter.calls[0]["invalid_sql_output"]


def test_sqlite_failed_repair_stops():
    from data_agent.llm.client import ModelError

    class Meter:
        def __init__(self):
            self.calls = []

        def ask(self, messages, **options):
            self.calls.append(dict(tools=[], output="<｜｜DSML｜｜ calls>"))
            return SimpleNamespace(content=self.calls[-1]["output"], tool_calls=[])

    meter = Meter()
    with closing(sqlite3.connect(":memory:")) as db, pytest.raises(ModelError):
        predict(meter, db, "demo", "number?")
    assert len(meter.calls) == 2


def test_sample_keeps_order_and_duplicates_but_ex_uses_sets():
    from data_agent.bird import query
    from data_agent.evaluation.sqlite_agent import SQLiteAdapter
    with closing(sqlite3.connect(":memory:")) as db:
        sql = "SELECT 2 AS n UNION ALL SELECT 1 UNION ALL SELECT 2 ORDER BY n DESC"
        assert SQLiteAdapter(db, "demo").sample(sql)["sample"] == "[[2], [2], [1]]"
        assert query(db, sql, 5) == {(1,), (2,)}


def test_bird_runner_only_schedules_baseline_and_agent(monkeypatch, tmp_path):
    from data_agent.evaluation import runner
    import sys

    (tmp_path / "dev.json").write_text("[]")
    commands = []
    monkeypatch.setattr(sys, "argv", ["runner", "--suite", "bird", "--bird-root", str(tmp_path),
                                     "--out", str(tmp_path / "out"), "--limit", "10"])
    def capture(args, **kwargs):
        commands.append(args)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(runner.subprocess, "run", capture)
    runner.main()
    assert [args[args.index("--mode")+1] for args in commands] == ["baseline", "agent"]
    assert all("--draft-dir" not in args and args[args.index("--limit")+1] == "10" for args in commands)


def test_usage_counts_multiple_tools_and_excludes_grading():
    from data_agent.evaluation.report import usage

    rows = [dict(trace=[dict(tools=[{}, {}]), dict(tools=[])], tokens=100, response_ms=10,
                 elapsed_ms=900, judge_usage=dict(tokens=300)),
            dict(trace=[dict(tools=[])], tokens=50, response_ms=20, elapsed_ms=800)]
    assert usage(rows) == dict(tokens=75, tools=1, p95_ms=20)


def test_bird_glossary_is_scoped_and_excludes_gold(tmp_path):
    from data_agent.evaluation.bird_run import case_glossary
    from data_agent.evaluation.sqlite_agent import SQLiteAdapter
    import yaml

    note = "Ratio: A / B # percentage\n'yes' = 1"
    case = dict(db_id="demo", question_id=1, evidence=note, SQL="SECRET GOLD")
    first = case_glossary(tmp_path, case)
    second = case_glossary(tmp_path, dict(case, question_id=2, evidence=""))
    saved = yaml.safe_load((tmp_path / "glossary/1.yaml").read_text())
    assert saved == {"db_id": "demo", "question_id": 1, "evidence": note}
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("CREATE TABLE t(id INT);CREATE TABLE other(label TEXT);")
        tools = SQLiteAdapter(db, "demo", first).registry()
        other = SQLiteAdapter(db, "demo", second).registry()
        assert tools.execute("lookup_term", {"term": "ratio"})["data"]["evidence"] == note
        assert not other.execute("lookup_term", {})["data"]["available"]
        assert not other.execute("lookup_term", {"question_id": 1})["ok"]
        assert tools.execute("list_tables", {})["data"]["tables"] == ["other", "t"]
        schema = tools.execute("get_schema", {"table_names": ["t"]})["data"]["schema"]
        assert "# Table: t" in schema and "other" not in schema
        assert not tools.execute("get_schema", {"table_names": ["bad"]})["ok"]


def test_bird_agent_fetches_context_through_tools():
    from data_agent.llm.client import Function, ToolCall, Turn

    class Model:
        def __init__(self):
            self.calls = []

        def ask(self, messages, **options):
            if not self.calls:
                assert messages[-1] == {"role": "user", "content": "How many?"}
                assert "secret_note" not in str(messages) + str(options)
                assert "hidden_table" not in str(messages) + str(options)
                calls = [ToolCall(id=name, function=Function(name=name, arguments="{}"))
                         for name in ("get_schema", "lookup_term")]
                self.calls.append(dict(tools=[c.model_dump() for c in calls]))
                return Turn(tool_calls=calls)
            assert "hidden_table" in messages[-2]["content"]
            assert "secret_note" in messages[-1]["content"]
            self.calls.append(dict(tools=[]))
            return Turn(content="SELECT COUNT(*) FROM hidden_table")

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE hidden_table(id INT)")
        meter = Model()
        assert predict(meter, db, "demo", "How many?", glossary="secret_note").startswith("SELECT")
        assert len(meter.calls[0]["observations"]) == 2


def test_compared_call_and_token_metrics(tmp_path):
    from data_agent.evaluation.common import save
    from data_agent.evaluation.report import compare_group

    for folder, n in (("before", 3), ("after", 2)):
        target = tmp_path / folder
        save(target / "manifest.json", {"model": "offline", "ids": [7]})
        save(target / "cases/7.json", dict(question_id=7, db_id="d", status="correct",
             trace=[{"tools": [1, 2]}] * n, tokens=100*n, response_ms=50*n))
    diff = compare_group(tmp_path / "before", tmp_path / "after")
    assert diff["before"]["tools"] == 6
    assert diff["after"] == dict(success_percent=100, model_calls=2, tools=4, tokens=200, p95_ms=100)

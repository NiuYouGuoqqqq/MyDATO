from contextlib import closing
import sqlite3

import pytest

from data_agent.evaluation.sqlite_agent import SQLiteAdapter, predict
from data_agent.evaluation.sqlite_plan import optimize


@pytest.fixture
def database():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE parent(id INTEGER, name TEXT);
            CREATE TABLE child(pid INTEGER, label TEXT);
            INSERT INTO parent VALUES (1,'X'), (1,'Y'), (2,'Z'), (NULL,'N');
            INSERT INTO child VALUES (1,'a'), (1,'a'), (NULL,'a'), (2,'b');
        """)
        yield db


@pytest.mark.parametrize("condition", ["c.pid=p.id", "p.id=c.pid"])
def test_membership_rewrite(database, condition):
    sql = f"""SELECT p.* FROM parent p WHERE EXISTS (
        SELECT 1 FROM child c WHERE c.label='a' AND {condition}) ORDER BY p.name"""
    rewritten = optimize(database, sql)
    assert " IN (" in rewritten
    assert list(database.execute(sql)) == list(database.execute(rewritten)) == [(1, "X"), (1, "Y")]
    assert not any("CORRELATED" in line[3] for line in database.execute("EXPLAIN QUERY PLAN " + rewritten))


@pytest.mark.parametrize("predicate", [
    "NOT EXISTS (SELECT 1 FROM child c WHERE c.pid=p.id)",
    "EXISTS (SELECT 1 FROM child c WHERE c.pid=p.id OR c.label='a')",
    "EXISTS (SELECT 1 FROM child c WHERE c.pid=p.id AND c.label=p.name)",
    "EXISTS (SELECT COUNT(*) FROM child c WHERE c.pid=p.id)",
    "EXISTS (SELECT 1 FROM child c WHERE c.pid=p.id LIMIT 0)",
    "EXISTS (SELECT 1 FROM child c WHERE c.pid=p.id) OR p.id IS NULL",
    "EXISTS (SELECT 1 FROM child c WHERE c.pid=p.id COLLATE NOCASE)",
])
def test_preserve_unsafe_shapes(database, predicate):
    sql = "SELECT p.id FROM parent p WHERE " + predicate
    assert optimize(database, sql) == sql


def test_indexed_lookup_preserved(database):
    database.execute("CREATE INDEX by_pid ON child(pid)")
    sql = "SELECT p.id FROM parent p WHERE EXISTS(SELECT 1 FROM child c WHERE c.pid=p.id)"
    assert optimize(database, sql) == sql


def test_sample_cache_is_per_question(database):
    adapter = SQLiteAdapter(database, "demo")
    sql = "SELECT name FROM parent ORDER BY name"
    result = adapter.sample(sql)
    database.execute("DELETE FROM parent")
    assert adapter.sample(sql + ";") == result
    assert SQLiteAdapter(database, "demo").sample(sql)["sample"] == "[]"


class Script:
    model = "offline"

    def __init__(self, *answers):
        self.calls = []
        self.answers = iter(answers)

    def ask(self, messages, **options):
        from types import SimpleNamespace
        assert {t["function"]["name"] for t in options["tools"]} == {
            "list_tables", "get_schema", "lookup_term", "probe", "verify", "submit_sql"}
        sql = next(self.answers)
        self.calls.append(dict(output=sql, tools=[], tokens=1))
        return SimpleNamespace(content=sql, tool_calls=[])


@pytest.mark.parametrize("sql", [
    "SELECT name FROM parent WHERE id = 2",
    "SELECT name FROM parent WHERE name = 'unknown'",
    "SELECT name FROM parent WHERE name = 'X'",
    "SELECT name FROM parent WHERE id = 55 GROUP BY name",
    "SELECT p.name FROM parent p JOIN child c ON p.id = c.pid",
])
def test_keep_draft_without_clear_error(database, sql):
    meter = Script(sql)
    assert predict(meter, database, "demo", "q") == sql
    assert len(meter.calls) == 1
    assert not meter.calls[0]["tools"]


def test_agent_controls_probe_and_verify(database):
    import json
    from data_agent.llm.client import Function, ToolCall, Turn

    class Model:
        def __init__(self):
            self.calls = []

        def ask(self, messages, **options):
            step = len(self.calls)
            if step:
                assert messages[-1]["role"] == "tool"
                result = json.loads(messages[-1]["content"])
                if step == 1:
                    assert "X" in result["data"]["sample"]
                if step == 2:
                    assert "no such column" in result["error"]["message"]
            if step == 2:
                self.calls.append(dict(tools=[]))
                return Turn(content="SELECT name FROM parent WHERE name='X'")
            name, sql = [("probe", "SELECT DISTINCT name FROM parent"),
                         ("verify", "SELECT bad FROM parent")][step]
            call = ToolCall(id=str(step), function=Function(name=name, arguments=json.dumps({"sql": sql})))
            self.calls.append(dict(tools=[call.model_dump()]))
            return Turn(tool_calls=[call])

    meter = Model()
    assert predict(meter, database, "demo", "q") == "SELECT name FROM parent WHERE name='X'"
    assert len(meter.calls) == 3


def test_submit_repairs_and_finishes_without_another_model_call(database):
    from data_agent.evaluation.sqlite_agent import run_agent
    from data_agent.llm.client import Function, ToolCall, Turn
    import json

    class Model:
        def __init__(self):
            self.calls = []

        def ask(self, messages, **options):
            step = len(self.calls)
            assert step < 2
            if step:
                assert "no such column" in messages[-1]["content"]
            sql = "SELECT 42" if step else "SELECT missing FROM parent"
            fn = Function(name="submit_sql", arguments=json.dumps({"sql": sql}))
            call = ToolCall(id=str(step), function=fn)
            self.calls.append(dict(tools=[call.model_dump()]))
            return Turn(tool_calls=[call])

    model = Model()
    adapter = SQLiteAdapter(database, "demo")
    assert run_agent(model, adapter, "q") == "SELECT 42"
    assert adapter.submitted == ("SELECT 42", "SELECT 42", {(42,)})
    assert len(model.calls) == 2
    assert model.calls[-1]["observations"]


def test_compact_catalog_and_scoped_details(database):
    database.execute("CREATE TABLE wide (" + ",".join(f"c{i} TEXT" for i in range(50)) + ")")
    registry = SQLiteAdapter(database, "demo").registry()
    index = registry.execute("get_schema", {})["data"]["schema"]
    assert "c49" in index and "c49:TEXT" not in index
    detail = registry.execute("get_schema", {"table_names": ["wide"]})["data"]["schema"]
    assert "c49:TEXT" in detail and "parent" not in detail


def test_probe_limits_and_read_only_submission(database):
    registry = SQLiteAdapter(database, "demo").registry()
    for kind, cap in [("probe", 3), ("verify", 1)]:
        for i in range(cap):
            assert registry.execute(kind, {"sql": f"SELECT {i}"})["ok"]
        assert registry.execute(kind, {"sql": "SELECT 9"})["error"]["code"] == "budget"
    for sql in ["DELETE FROM parent", "SELECT 1; DELETE FROM parent"]:
        assert not registry.execute("submit_sql", {"sql": sql})["ok"]
    assert database.execute("SELECT COUNT(*) FROM parent").fetchone()[0] == 4


def test_submit_must_be_alone_and_probe_budget_hides_only_probe(database):
    import json
    from data_agent.evaluation.sqlite_agent import run_agent
    from data_agent.llm.client import Function, ToolCall, Turn

    class Model:
        def __init__(self):
            self.calls = []

        def ask(self, messages, **options):
            step = len(self.calls)
            assert step < 2
            if step == 0:
                batch = [("submit_sql", "SELECT 999"), ("probe", "SELECT 1"),
                         ("probe", "SELECT 2"), ("probe", "SELECT 3")]
            else:
                names = {t["function"]["name"] for t in options["tools"]}
                assert "probe" not in names and {"submit_sql", "verify"} <= names
                assert "mixed_submission" in messages[-4]["content"]
                batch = [("submit_sql", "SELECT 3")]
            calls = [ToolCall(id=f"{step}-{i}", function=Function(name=name, arguments=json.dumps({"sql": sql})))
                     for i, (name, sql) in enumerate(batch)]
            self.calls.append(dict(tools=[c.model_dump() for c in calls]))
            return Turn(tool_calls=calls)

    executed = []
    database.set_trace_callback(executed.append)
    assert run_agent(Model(), SQLiteAdapter(database, "demo"), "q") == "SELECT 3"
    assert "SELECT 999" not in executed
    assert executed.count("SELECT 3") == 1

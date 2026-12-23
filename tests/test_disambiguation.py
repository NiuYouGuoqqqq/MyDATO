import sqlite3
from contextlib import closing

from data_agent.query.executor import bounded_sql, read_result
from data_agent.tools import build_registry


def test_exact_terms():
    registry = build_registry(lambda sql: None)
    metric = registry.execute("get_metric", {"metric_name": "revenue"})
    for term in ["销售额", "实付金额", "REVENUE"]:
        assert registry.execute("lookup_term", {"term": term}) == metric
    assert not registry.execute("lookup_term", {"term": "净收入"})["ok"]


def test_probe_through_guard():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE orders(status TEXT)")
        values = ["east Bohemia", "east Bohemia", "west Bohemia"] + [f"test{i}" for i in range(11)]
        db.executemany("INSERT INTO orders VALUES (?)", [(v,) for v in values])

        def execute(sql):
            checked, limit = bounded_sql(sql, 100)
            with closing(db.cursor()) as cursor:
                return read_result(cursor, sql, checked, limit)

        registry = build_registry(execute)

        def probe(keyword):
            return registry.execute("probe_values", dict(table_name="orders", column="status", keyword=keyword))

        assert probe("East Bohemia")["data"] == dict(values=["east Bohemia"], status="unique", truncated=False)
        assert probe("Bohemia")["data"]["status"] == "ambiguous"
        assert probe("x' OR 1=1 --")["data"]["status"] == "no_match"
        assert not probe("%")["ok"]
        data = probe("test")["data"]
        assert data["truncated"] and len(data["values"]) == 10 and data["status"] == "ambiguous"

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from data_agent.bird import connect, generate, prompt, query, sample, summary


def test_sampling():
    rows = [{"difficulty": "simple" if i < 8 else "hard", "id": i} for i in range(10)]
    selected = sample(rows, 5, 42)
    assert selected == sample(rows, 5, 42)
    assert len({r["id"] for r in selected}) == 5
    assert sum(r["difficulty"] == "hard" for r in selected) == 1


def test_compare_and_restrict(tmp_path):
    path = tmp_path / "test.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("create table t(x); insert into t values(1),(1),(2);")
    with closing(connect(path)) as db:
        assert query(db, "select x from t", 1) == query(db, "select 2 union all select 1", 1)
        for sql in ["delete from t", "attach ':memory:' as other", "pragma user_version",
                    "select 1; select 2", "select load_extension('missing')"]:
            with pytest.raises(sqlite3.Error):
                query(db, sql, 1)
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            query(db, "with recursive t(x) as (select 1 union all select x+1 from t) select sum(x) from t", 0)


def test_generation_and_scores():
    def create(**kw):
        assert "secret" not in str(kw)
        message = SimpleNamespace(content="```sql\nSELECT 1\n```")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    content = prompt(dict(question="test", evidence="hint", SQL="secret"), "schema")
    assert generate(client, "model", content) == "SELECT 1"
    records = [dict(status=s, difficulty="simple") for s in ("correct", "mismatch", "sql_error")]
    assert summary(records)["overall"]["ex_percent"] == 33.33

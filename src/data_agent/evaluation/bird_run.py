import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from openai import OpenAI
from data_agent.bird import SYSTEM, connect, prompt, query, sample, summary
from data_agent.config import ModelSettings
from .common import Meter, batch, save


def clean(text):
    return re.sub(r"^\x60{3}(?:sqlite|sql)?\s*|\s*\x60{3}$", "", (text or "").strip(), flags=re.I).strip()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--mode", choices=["baseline", "schema", "probe", "agent"], default="baseline")
    p.add_argument("--limit", type=int, default=120)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--workers", type=int, default=6)
    a = p.parse_args()
    raw = (a.root / "dev.json").read_bytes()
    rows = json.loads(raw)
    cases = sample(rows, a.limit or len(rows), a.seed)
    cfg = ModelSettings(_env_file=".env")
    paths = {r["db_id"]: a.root / "dev_databases" / r["db_id"] / (r["db_id"]+".sqlite") for r in cases}
    schemas = {}
    for name, path in paths.items():
        with closing(connect(path)) as db:
            schemas[name] = "\n".join(x[0] for x in db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"))
    manifest = dict(mode=a.mode, model=cfg.data_agent_model, seed=a.seed, temperature=0,
                    dataset=hashlib.sha256(raw).hexdigest(), ids=[r["question_id"] for r in cases],
                    sqlite=sqlite3.sqlite_version, timeout=30, system=SYSTEM,
                    schema_hash=hashlib.sha256(json.dumps(schemas, sort_keys=True).encode()).hexdigest())
    def run(row):
        meter = Meter(client, cfg.data_agent_model)
        name = row["db_id"]
        item = dict(db_id=name, difficulty=row["difficulty"], question=row["question"])
        with closing(connect(paths[name])) as db:
            gold = query(db, row["SQL"], 30)
            if a.mode == "baseline":
                messages = [dict(role="system", content=SYSTEM),
                            dict(role="user", content=prompt(row, schemas[name]))]
                sql = clean(meter.ask(messages).content)
            else:
                from .sqlite_agent import predict
                sql = predict(meter, db, name, row["question"], row.get("evidence",""), a.mode)
            try:
                result = query(db, sql, 30)
                item.update(status="correct" if result == gold else "mismatch", rows=len(result))
            except (sqlite3.Error, ValueError) as exc:
                item.update(status="sql_error", error=str(exc))
        return dict(**item, prediction=sql, trace=meter.calls, **meter.stats())
    with OpenAI(api_key=cfg.openai_api_key.get_secret_value(), base_url=cfg.openai_base_url or None,
                timeout=100, max_retries=1) as client:
        records = batch(a.out, manifest, cases, run, a.workers)
    save(a.out / "summary.json", summary(records))


if __name__ == "__main__":
    main()

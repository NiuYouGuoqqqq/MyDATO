import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from time import perf_counter

import yaml
from openai import OpenAI
from data_agent.agent.runtime import AgentError
from data_agent.llm.client import ModelError
from data_agent.bird import SYSTEM, connect, ddl, prompt, query, sample, summary
from data_agent.config import ModelSettings
from .common import Meter, batch, clean, save
from .sqlite_agent import SQLiteAdapter, profile, run_agent
from .sqlite_plan import optimize


def case_glossary(directory, row):
    """Only the current question's BIRD annotation may enter the tool context."""
    path = directory / "glossary" / f"{int(row['question_id'])}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"db_id": row["db_id"], "question_id": row["question_id"],
             "evidence": row.get("evidence") or ""}
    path.write_text(yaml.safe_dump(entry, allow_unicode=True, sort_keys=False), encoding="utf-8")
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if loaded != entry:
        raise ValueError("BIRD 词典与当前题目不一致")
    return loaded["evidence"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--mode", choices=["baseline", "agent"], default="baseline")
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
            schemas[name] = ddl(db)
    manifest = dict(mode=a.mode, model=cfg.data_agent_model, seed=a.seed, temperature=0,
                    dataset=hashlib.sha256(raw).hexdigest(), ids=[r["question_id"] for r in cases],
                    sqlite=sqlite3.sqlite_version, timeout=30, system=SYSTEM,
                    schema_hash=hashlib.sha256(json.dumps(schemas, sort_keys=True).encode()).hexdigest())
    manifest.update(protocol="ddl-yaml-react-v2")
    if a.mode == "agent":
        policy = profile()
        manifest.update(runtime="langgraph-react-submit-v1", system=policy.system_prompt,
                        max_steps=100, final_prompt=policy.sql_final_prompt)

    def run(row):
        meter = Meter(client, cfg.data_agent_model)
        name = row["db_id"]
        item = dict(db_id=name, difficulty=row["difficulty"], question=row["question"])
        with closing(connect(paths[name])) as db:
            gold = query(db, row["SQL"], 30)
            glossary = case_glossary(a.out, row) if a.mode == "agent" else None
            adapter = None
            started = perf_counter()
            try:
                if a.mode == "baseline":
                    messages = [dict(role="system", content=SYSTEM), dict(role="user", content=prompt(row, schemas[name]))]
                    sql = clean(meter.ask(messages).content)
                else:
                    adapter = SQLiteAdapter(db, name, glossary)
                    sql = run_agent(meter, adapter, row["question"])
            except (AgentError, ModelError) as exc:
                return dict(**item, prediction="", status="agent_error", error=str(exc),
                            response_ms=round(1000 * (perf_counter() - started)),
                            trace=meter.calls, **meter.stats())
            submitted = adapter.submitted if adapter else None
            planned = submitted[1] if submitted else optimize(db, sql)
            if planned != sql:
                meter.calls[-1].update(rewrite="correlated_exists_to_in", original_sql=sql)
                sql = planned
            try:
                result = submitted[2] if submitted else query(db, sql, 30)
                item.update(status="correct" if result == gold else "mismatch", rows=len(result))
            except (sqlite3.Error, ValueError) as exc:
                item.update(status="sql_error", error=str(exc))
            item["response_ms"] = round(1000 * (perf_counter() - started))
        return dict(**item, prediction=sql, trace=meter.calls, **meter.stats())
    with OpenAI(api_key=cfg.openai_api_key.get_secret_value(), base_url=cfg.openai_base_url or None,
                timeout=100, max_retries=1) as client:
        records = batch(a.out, manifest, cases, run, a.workers)
    save(a.out / "summary.json", summary(records))


if __name__ == "__main__":
    main()

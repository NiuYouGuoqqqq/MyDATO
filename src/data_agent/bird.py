"""Single-turn BIRD Dev baseline, independent of the production MySQL agent."""
import argparse
import hashlib
import json
import random
import re
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

SYSTEM = "Return one SQLite SELECT query only. Use the supplied schema and evidence. No explanations."


def sample(rows, n, seed):
    if not 1 <= n <= len(rows):
        raise ValueError("Sample size outside dataset")
    groups = defaultdict(list)
    for row in rows:
        groups[row["difficulty"]].append(row)
    rng = random.Random(seed)
    # Largest remainder allocation preserves the requested total.
    quotas = {k: len(v) * n / len(rows) for k, v in groups.items()}
    counts = {k: int(q) for k, q in quotas.items()}
    order = sorted(groups, key=lambda k: counts[k] - quotas[k])
    for k in order[:n - sum(counts.values())]:
        counts[k] += 1
    chosen = [r for k, v in groups.items() for r in rng.sample(v, counts[k])]
    rng.shuffle(chosen)
    return chosen


def connect(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    db.execute("PRAGMA query_only=ON")
    return db


def query(db, sql, timeout, *, ordered=False):
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
               sqlite3.SQLITE_RECURSIVE}
    def authorize(op, a, b, source, trigger):
        return sqlite3.SQLITE_OK if op in allowed else sqlite3.SQLITE_DENY
    end = time.monotonic() + timeout
    db.set_authorizer(authorize)
    db.set_progress_handler(lambda: time.monotonic() >= end, 1000)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8_000_000)
    try:
        cur = db.execute(sql)
        if not cur.description:
            raise sqlite3.OperationalError("Expected a query")
        return list(cur) if ordered else set(cur)
    finally:
        db.set_progress_handler(None, 0)
        db.set_authorizer(None)


def ddl(db):
    return "\n".join(x[0] for x in db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"))


def prompt(row, schema):
    return f"Schema:\n{schema}\nEvidence: {row.get('evidence', '')}\nQuestion: {row['question']}"


def generate(client, model, content):
    result = client.chat.completions.create(
        model=model, temperature=0,
        messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}])
    choice = result.choices[0]
    sql = (choice.message.content or "").strip()
    return re.sub(r"^\x60{3}(?:sqlite|sql)?\s*|\s*\x60{3}$", "", sql, flags=re.I).strip()


def summary(records):
    def score(group):
        correct = sum(r["status"] == "correct" for r in group)
        return dict(total=len(group), correct=correct, ex_percent=round(100 * correct / len(group), 2))
    return dict(overall=score(records), statuses=dict(Counter(r["status"] for r in records)),
                difficulty={d: score([r for r in records if r["difficulty"] == d])
                            for d in sorted({r["difficulty"] for r in records})})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--limit", type=int, default=10, help="0 for all")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--out", type=Path, default=Path(".dataagent/bird"))
    parser.add_argument("--check", action="store_true", help="only execute reference queries")
    args = parser.parse_args()
    raw = (args.root / "dev.json").read_bytes()
    rows = json.loads(raw)
    cases = sample(rows, args.limit or len(rows), args.seed)
    paths = {r["db_id"]: args.root / "dev_databases" / r["db_id"] / (r["db_id"] + ".sqlite")
             for r in cases}
    schemas = {}
    for name, path in paths.items():
        with closing(connect(path)) as db:
            schemas[name] = ddl(db)
    if args.check:
        for row in cases:
            with closing(connect(paths[row["db_id"]])) as db:
                query(db, row["SQL"], args.timeout)
        print(f"Reference queries OK: {len(cases)}, databases: {len(paths)}")
        return

    from openai import OpenAI
    from .config import ModelSettings
    cfg = ModelSettings(_env_file=".env")
    model = cfg.data_agent_model
    manifest = dict(model=model, seed=args.seed, timeout=args.timeout, temperature=0,
                    dataset=hashlib.sha256(raw).hexdigest(), system=SYSTEM,
                    ids=[r["question_id"] for r in cases], sqlite=sqlite3.sqlite_version,
                    prompts=hashlib.sha256(json.dumps([prompt(r, schemas[r["db_id"]])
                                                       for r in cases]).encode()).hexdigest())
    args.out.mkdir(parents=True, exist_ok=True)
    meta = args.out / "manifest.json"
    if meta.exists() and json.loads(meta.read_text()) != manifest:
        parser.error("Run configuration changed. Choose another --out directory.")
    meta.write_text(json.dumps(manifest, indent=2))
    log = args.out / "results.jsonl"
    records = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    if [r["question_id"] for r in records] != manifest["ids"][:len(records)]:
        parser.error("Unexpected result IDs")
    with OpenAI(api_key=cfg.openai_api_key.get_secret_value(), base_url=cfg.openai_base_url or None,
                timeout=90, max_retries=0) as client, log.open("a") as stream:
        for row in cases[len(records):]:
            item = {k: row[k] for k in ("question_id", "db_id", "difficulty")}
            name = row["db_id"]
            with closing(connect(paths[name])) as db:
                gold = query(db, row["SQL"], args.timeout)
                sql = generate(client, model, prompt(row, schemas[name]))
                item["prediction"] = sql
                try:
                    predicted = query(db, sql, args.timeout)
                    item["status"] = "correct" if predicted == gold else "mismatch"
                except (sqlite3.Error, ValueError) as exc:
                    item.update(status="sql_error", error=str(exc))
            records.append(item)
            print(json.dumps(item), file=stream, flush=True)
            print(len(records), item["question_id"], item["status"], flush=True)
    result = summary(records)
    (args.out / "summary.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result))


if __name__ == "__main__":
    main()

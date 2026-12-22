"""Import the latest completed SQLite sessions for one user and current source only."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "src"))

from data_agent.agent.mysql_memory import mysql_memory
from data_agent.config import DatabaseSettings, ModelSettings


def migrate(directory, saver, memory):
    scope = memory.namespace[-1]
    threads = items = 0
    sessions = directory / "sessions.sqlite"
    if sessions.exists():
        with closing(sqlite3.connect(sessions.as_uri() + "?mode=ro", uri=True)) as conn:
            serde = SqliteSaver(conn).serde
            seen = set()
            for key, kind, payload, meta in conn.execute("""
                    SELECT thread_id,type,checkpoint,metadata FROM checkpoints
                    WHERE checkpoint_ns='' AND thread_id LIKE ? ORDER BY checkpoint_id DESC""",
                    (scope + ":%",)):
                if key in seen:
                    continue
                thread = json.loads(key.split(":", 1)[1])[0]
                cfg = {"configurable": {"thread_id": scope + ":" + thread}}
                checkpoint = serde.loads_typed((kind, payload))
                if "answer" not in (checkpoint.get("updated_channels") or []):
                    continue
                seen.add(key)
                if not saver.get_tuple(cfg):
                    saver.put(cfg, checkpoint, json.loads(meta), {})
                    threads += 1
    store = directory / "memory.sqlite"
    if store.exists():
        with closing(sqlite3.connect(store.as_uri() + "?mode=ro", uri=True)) as conn:
            for kind, limit in (("prefs", 8), ("cases", 50)):
                ns = memory.namespace + (kind,)
                remaining = limit - len(memory.store.search(ns, limit=limit))
                for key, payload in conn.execute(
                        "SELECT key,value FROM store WHERE prefix=? ORDER BY updated_at DESC",
                        (".".join(ns),)):
                    if remaining <= 0:
                        break
                    if not memory.store.get(ns, key):
                        memory.store.put(ns, key, json.loads(payload))
                        remaining -= 1
                        items += 1
    return threads, items


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--user", default="local")
    args = parser.parse_args()
    env = root / ".env"
    backend = mysql_memory(DatabaseSettings(_env_file=env), ModelSettings(_env_file=env), args.user, env)
    if not backend:
        raise SystemExit("请先配置 MySQL 记忆库")
    threads, items = migrate(root / ".dataagent", *backend)
    print(f"新增会话 {threads}，新增长期记忆 {items}。原 SQLite 文件保留。")

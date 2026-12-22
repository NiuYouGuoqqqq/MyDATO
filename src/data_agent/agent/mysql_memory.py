"""MySQL backends for DataAgent's completed-turn graph and scoped Store operations."""
import asyncio
import json
from contextlib import contextmanager
from datetime import timezone

import pymysql
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.store.base import BaseStore, GetOp, Item, PutOp, SearchItem, SearchOp

from data_agent.config import MemorySettings
from .long_term import LongTermMemory


def session_key(name, settings, config):
    # Keep the same scope derivation as the original SQLite sessions.
    scope = [name, config.openai_base_url, config.data_agent_model]
    if settings:
        scope.extend([settings.host, settings.port, settings.database, settings.user,
                      {k: sorted(v) for k, v in settings.allowed_columns.items()}])
    return json.dumps(scope, sort_keys=True, ensure_ascii=False)


class MemoryDB:
    def __init__(self, settings, db):
        if not settings.user or not settings.password or settings.user == db.user:
            raise ValueError("请配置独立的 MySQL 记忆账号和密码")
        self.settings, self.db = settings, db

    @contextmanager
    def cursor(self):
        cfg = self.settings
        with pymysql.connect(host=cfg.host or self.db.host, port=cfg.port or self.db.port,
                             database=cfg.database, user=cfg.user,
                             password=cfg.password.get_secret_value(), charset="utf8mb4",
                             connect_timeout=5, read_timeout=10, write_timeout=10,
                             init_command="SET time_zone = '+00:00'") as conn:
            with conn.cursor() as cur:
                yield cur
            conn.commit()


class MySQLSaver(BaseCheckpointSaver):
    """Latest completed exchange only. Used with the outer graph's exit durability."""
    def __init__(self, db):
        super().__init__()
        self.db = db

    @staticmethod
    def identity(config):
        cfg = config["configurable"]
        scope, _, thread = cfg["thread_id"].partition(":")
        if len(scope) != 64 or not 1 <= len(thread) <= 255 or cfg.get("checkpoint_ns"):
            raise ValueError("需要带作用域的外层会话，ID 限 1–255 字符")
        return scope, thread

    def get_tuple(self, config):
        with self.db.cursor() as cur:
            cur.execute("""SELECT checkpoint_id,history,summary,tasks,graph_state,metadata
                           FROM agent_threads WHERE scope_id=%s AND thread_id=%s""", self.identity(config))
            row = cur.fetchone()
        if not row or config["configurable"].get("checkpoint_id") not in (None, row[0]):
            return None
        checkpoint = json.loads(row[4])
        checkpoint["channel_values"].update(history=json.loads(row[1]), summary=row[2], tasks=json.loads(row[3]))
        cfg = dict(config["configurable"], checkpoint_id=row[0], checkpoint_ns="")
        return CheckpointTuple({"configurable": cfg}, checkpoint, json.loads(row[5]), pending_writes=[])

    def put(self, config, checkpoint, metadata, new_versions):
        scope, thread = self.identity(config)
        cfg = dict(thread_id=scope + ":" + thread, checkpoint_ns="", checkpoint_id=checkpoint["id"])
        # LangGraph also calls put on error with an unconsumed input branch.
        if "answer" not in (checkpoint.get("updated_channels") or []):
            return {"configurable": cfg}
        values = dict(checkpoint["channel_values"])
        history = values.pop("history")
        summary = values.pop("summary", "")
        tasks = values.pop("tasks", [])
        state = dict(checkpoint, channel_values=values)
        fields = (checkpoint["id"], json.dumps(history), summary, json.dumps(tasks),
                  json.dumps(state), json.dumps(metadata))
        previous = config["configurable"].get("checkpoint_id")
        with self.db.cursor() as cur:
            if previous:
                cur.execute("""UPDATE agent_threads SET checkpoint_id=%s,history=%s,summary=%s,
                               tasks=%s,graph_state=%s,metadata=%s
                               WHERE scope_id=%s AND thread_id=%s AND checkpoint_id=%s""",
                            (*fields, scope, thread, previous))
                if not cur.rowcount:
                    raise RuntimeError("会话已被其他请求修改，请重新加载")
            else:
                cur.execute("""INSERT INTO agent_threads
                               (scope_id,thread_id,title,checkpoint_id,history,summary,tasks,graph_state,metadata)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                            (scope, thread, values["question"][:100], *fields))
        return {"configurable": cfg}

    def put_writes(self, config, writes, task_id, task_path=""):
        # Failed/in-flight tasks are never replayed.
        pass

    def delete_thread(self, thread_id):
        with self.db.cursor() as cur:
            cur.execute("DELETE FROM agent_threads WHERE scope_id=%s AND thread_id=%s",
                        self.identity({"configurable": {"thread_id": thread_id}}))

    def recent(self, scope):
        with self.db.cursor() as cur:
            cur.execute("""SELECT thread_id,title FROM agent_threads WHERE scope_id=%s
                           ORDER BY updated_at DESC LIMIT 50""", (scope,))
            return [{"id": row[0], "title": row[1]} for row in cur.fetchall()]


class MySQLStore(BaseStore):
    """Exact namespaces for LongTermMemory preferences and cases."""
    def __init__(self, db):
        self.db = db

    async def abatch(self, ops):
        return await asyncio.to_thread(self.batch, list(ops))

    def batch(self, ops):
        with self.db.cursor() as cur:
            return [self._run(cur, op) for op in ops]

    def _run(self, cur, op):
        if not isinstance(op, (GetOp, SearchOp, PutOp)):
            raise NotImplementedError("仅支持项目使用的 get/search/put/delete")
        ns = op.namespace_prefix if isinstance(op, SearchOp) else op.namespace
        if len(ns) != 3 or ns[0] != "dataagent" or ns[2] not in ("prefs", "cases"):
            raise ValueError("记忆命名空间不正确")
        base = " FROM agent_memories WHERE scope_id=%s AND kind=%s"
        if isinstance(op, PutOp):
            if op.ttl or op.index:
                raise NotImplementedError("未启用 TTL 或向量索引")
            if op.value is None:
                cur.execute("DELETE" + base + " AND memory_key=%s", (*ns[1:], op.key))
            else:
                payload = json.dumps(op.value, ensure_ascii=False)
                cur.execute("""INSERT INTO agent_memories (scope_id,kind,memory_key,payload)
                               VALUES (%s,%s,%s,%s) ON DUPLICATE KEY UPDATE
                               payload=%s,updated_at=CURRENT_TIMESTAMP(6)""",
                            (*ns[1:], op.key, payload, payload))
            return None
        select = "SELECT memory_key,payload,created_at,updated_at" + base

        def item(cls, row):
            return cls(namespace=ns, key=row[0], value=json.loads(row[1]),
                       created_at=row[2].replace(tzinfo=timezone.utc),
                       updated_at=row[3].replace(tzinfo=timezone.utc))

        if isinstance(op, GetOp):
            cur.execute(select + " AND memory_key=%s", (*ns[1:], op.key))
            row = cur.fetchone()
            return item(Item, row) if row else None
        if op.query or op.filter:
            raise NotImplementedError("仅支持命名空间查找")
        cur.execute(select + " ORDER BY updated_at DESC, memory_key LIMIT %s OFFSET %s",
                    (*ns[1:], op.limit, op.offset))
        return [item(SearchItem, row) for row in cur.fetchall()]


def mysql_memory(db, model, user="local", env_file=".env"):
    settings = MemorySettings(_env_file=env_file)
    if settings.user is None and settings.password is None:
        return None
    backend = MemoryDB(settings, db)
    with backend.cursor() as cur:
        for table in ("agent_threads", "agent_memories"):
            cur.execute(f"SELECT 1 FROM {table} LIMIT 0")
    return MySQLSaver(backend), LongTermMemory(MySQLStore(backend), user, session_key("", db, model))

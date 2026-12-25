"""Latest LangGraph checkpoint per run. The API holds the session lease."""
import json
from base64 import b64decode, b64encode
from threading import Lock

from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple, WRITES_IDX_MAP
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer


class RunSaver(BaseCheckpointSaver):
    def __init__(self, redis, prefix, db, ttl):
        super().__init__(serde=JsonPlusSerializer(allowed_msgpack_modules=[]))
        self.redis, self.prefix, self.db, self.ttl = redis, prefix, db, ttl
        # LangGraph may dispatch put and put_writes on separate threads.
        self.locks = [Lock() for _ in range(32)]

    def _read(self, rid):
        if self.db is None:
            data = self.redis.get(self.prefix + rid)
        else:
            with self.db.cursor() as cur:
                cur.execute("""SELECT payload FROM agent_run_snapshots
                               WHERE run_id=%s AND expires_at>UTC_TIMESTAMP()""", (rid,))
                row = cur.fetchone()
                data = row[0] if row else None
        if not data:
            return None
        payload = json.loads(data)
        if payload.get("scope") != self.prefix:
            return None
        return self.serde.loads_typed(("msgpack", b64decode(payload["msgpack"])))

    def _write(self, rid, record):
        kind, blob = self.serde.dumps_typed(record)
        if kind != "msgpack":
            raise ValueError("Unsupported checkpoint encoding")
        data = json.dumps({"scope": self.prefix, "msgpack": b64encode(blob).decode("ascii")})
        if self.db is None:
            self.redis.set(self.prefix + rid, data, ex=self.ttl)
            return
        with self.db.cursor() as cur:
            if record["metadata"]["step"] == -1:
                cur.execute("DELETE FROM agent_run_snapshots WHERE expires_at <= UTC_TIMESTAMP()")
            cur.execute("""INSERT INTO agent_run_snapshots (run_id,payload,expires_at)
                           VALUES (%s,%s,UTC_TIMESTAMP()+INTERVAL %s SECOND)
                           ON DUPLICATE KEY UPDATE payload=%s,expires_at=UTC_TIMESTAMP()+INTERVAL %s SECOND""",
                        (rid, data, self.ttl, data, self.ttl))

    @staticmethod
    def _config(rid, cid):
        return {"configurable": {"thread_id": rid, "checkpoint_ns": "", "checkpoint_id": cid}}

    def get_tuple(self, config):
        cfg = config["configurable"]
        rid = cfg["thread_id"]
        record = self._read(rid)
        if not record or cfg.get("checkpoint_ns"):
            return None
        checkpoint = record["checkpoint"]
        if cfg.get("checkpoint_id") not in (None, checkpoint["id"]):
            return None
        return CheckpointTuple(self._config(rid, checkpoint["id"]), checkpoint, record["metadata"],
                               pending_writes=list(record["writes"].values()))

    def put(self, config, checkpoint, metadata, new_versions):
        rid = config["configurable"]["thread_id"]
        with self.locks[hash(rid) % len(self.locks)]:
            self._write(rid, dict(checkpoint=checkpoint, metadata=metadata, writes={}))
        return self._config(rid, checkpoint["id"])

    def put_writes(self, config, writes, task_id, task_path=""):
        cfg = config["configurable"]
        rid = cfg["thread_id"]
        with self.locks[hash(rid) % len(self.locks)]:
            record = self._read(rid)
            if not record or record["checkpoint"]["id"] != cfg["checkpoint_id"]:
                return  # Already folded into a newer checkpoint.
            pending = record["writes"]
            for i, (channel, value) in enumerate(writes):
                index = WRITES_IDX_MAP.get(channel, i)
                key = f"{task_id}:{index}"
                if index < 0 or key not in pending:
                    pending[key] = (task_id, channel, value)
            self._write(rid, record)

    def delete_thread(self, thread_id):
        if self.db is None:
            self.redis.delete(self.prefix + thread_id)
        else:
            with self.db.cursor() as cur:
                cur.execute("DELETE FROM agent_run_snapshots WHERE run_id=%s", (thread_id,))

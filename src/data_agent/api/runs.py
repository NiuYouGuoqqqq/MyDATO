"""A worker owns execution. SSE readers only consume its ordered event log."""
import json
import logging
import threading
import time
from contextlib import contextmanager
from hashlib import sha256
from uuid import uuid4

from fastapi import HTTPException
from redis.exceptions import LockError, WatchError

TTL = 86400
LEASE = 60


class Runs:
    def __init__(self, agent, redis, db=None):
        self.agent, self.r, self.db = agent, redis, db
        self.prefix = "dataagent:" + agent.memory.scope + ":"

    def key(self, rid):
        return self.prefix + "run:" + rid

    def info(self, rid):
        data = self.r.hgetall(self.key(rid))
        if not data:
            raise HTTPException(404, "任务不存在或已过期")
        return data

    @contextmanager
    def session(self, thread, rid=None):
        key = self.prefix + "thread:" + sha256(thread.encode()).hexdigest()
        lock = self.r.lock(key, timeout=LEASE, thread_local=False)
        if not lock.acquire(blocking=True, blocking_timeout=0.15):
            raise HTTPException(409, "会话正在执行")
        closed = threading.Event()
        lost = threading.Event()
        stop = threading.Event()

        def monitor():
            try:
                with self.r.pubsub(ignore_subscribe_messages=True) as bus:
                    if rid:
                        bus.subscribe(self.key(rid))
                    renewal = time.monotonic() + LEASE / 3
                    while not closed.is_set():
                        if rid and bus.get_message(timeout=0.25):
                            stop.set()
                        if not rid:
                            closed.wait(0.25)
                        if time.monotonic() >= renewal:
                            lock.reacquire()
                            renewal = time.monotonic() + LEASE / 3
            except Exception:
                lost.set()
                logging.exception("Session lease monitor failed")

        def check():
            if lost.is_set() or not lock.owned():
                raise RuntimeError("Session lease lost")
            return stop.is_set() or bool(rid and self.r.hget(self.key(rid), "status") == "stopping")

        watcher = threading.Thread(target=monitor, daemon=True)
        try:
            owner = self.r.get(key + ":paused")
            if owner and owner != rid:
                raise HTTPException(409, "请先恢复已暂停的任务")
            watcher.start()
            yield check, key + ":paused"
        finally:
            closed.set()
            try:
                lock.release()
            except LockError:
                logging.warning("Expired session lock")

    def emit(self, rid, name, data, status=None):
        key = self.key(rid)
        with self.r.pipeline() as p:
            if status:
                p.hset(key, "status", status)
            p.xadd(key + ":events", {"event": name, "data": json.dumps(data, ensure_ascii=False)})
            p.expire(key, TTL)
            p.expire(key + ":events", TTL)
            p.execute()

    def read(self, rid, cursor):
        return self.r.xread({self.key(rid) + ":events": cursor}, count=100, block=1000)

    def stop(self, rid):
        key = self.key(rid)
        while True:
            with self.r.pipeline() as p:
                try:
                    p.watch(key)
                    status = p.hget(key, "status")
                    if not status:
                        raise HTTPException(404, "任务不存在")
                    if status != "running":
                        return {"status": status}
                    p.multi()
                    p.hset(key, "status", "stopping")
                    p.publish(key, "stop")
                    p.execute()
                    return {"status": "stopping"}
                except WatchError:
                    continue

    def start(self, thread, question, rid=None):
        resume = rid is not None
        rid = rid or uuid4().hex
        lease = self.session(thread, rid)
        check, paused = lease.__enter__()
        try:
            snapshot = None
            if resume:
                if self.info(rid)["status"] != "paused":
                    raise HTTPException(409, "任务未暂停")
                snapshot = self.load(rid)
            self.r.hset(self.key(rid), mapping=dict(thread_id=thread, question=question, status="running"))
            self.emit(rid, "start", dict(run_id=rid, thread_id=thread, resumed=resume))
            threading.Thread(target=self.worker, args=(rid, question, thread, snapshot, check, paused, lease),
                             daemon=True).start()
        except BaseException:
            lease.__exit__(None, None, None)
            raise
        return {"run_id": rid, "thread_id": thread}

    def worker(self, rid, question, thread, snapshot, check, paused, lease):
        from data_agent.agent.execution import Execution, Paused, execution

        start = time.monotonic()
        token = execution.set(Execution(check, snapshot))
        def trace(message):
            check()
            self.emit(rid, "progress", {"message": message})
        try:
            try:
                report = self.agent.run_report(question, trace, thread_id=thread)
                check()
                self.emit(rid, "report", report.model_dump(mode="json"))
                status = "completed"
            except Paused as exc:
                check()
                try:
                    self.save(rid, exc.payload)
                except Exception as error:
                    logging.error("Snapshot write failed (%s)", type(error).__name__)
                    self.emit(rid, "error", {"message": "快照写入失败，请检查记忆库表和权限"})
                    self.r.delete(paused)
                    self.emit(rid, "done", {}, "failed")
                    return
                self.r.set(paused, rid, ex=TTL)
                self.emit(rid, "paused", {"run_id": rid}, "paused")
                return
            except Exception as exc:
                logging.error("Run failed (%s)", type(exc).__name__)
                self.emit(rid, "error", {"message": "执行失败，请检查模型或数据库配置"})
                status = "failed"
            if snapshot:
                self.r.delete(paused)
                try:
                    self.remove(rid)
                except Exception:
                    logging.warning("Snapshot cleanup deferred until expiry")
            self.emit(rid, "done", {"elapsed_ms": round((time.monotonic()-start)*1000)}, status)
        finally:
            execution.reset(token)
            lease.__exit__(None, None, None)

    def save(self, rid, payload):
        data = json.dumps(payload, ensure_ascii=False)
        if not self.db:
            self.r.set(self.key(rid) + ":snapshot", data, ex=TTL)
            return
        with self.db.cursor() as cur:
            cur.execute("DELETE FROM agent_run_snapshots WHERE expires_at <= UTC_TIMESTAMP()")
            cur.execute("""INSERT INTO agent_run_snapshots VALUES (%s,%s,UTC_TIMESTAMP()+INTERVAL 1 DAY)
                           ON DUPLICATE KEY UPDATE payload=%s,expires_at=UTC_TIMESTAMP()+INTERVAL 1 DAY""",
                        (rid, data, data))

    def load(self, rid):
        if not self.db:
            data = self.r.get(self.key(rid) + ":snapshot")
        else:
            with self.db.cursor() as cur:
                cur.execute("""SELECT payload FROM agent_run_snapshots
                               WHERE run_id=%s AND expires_at>UTC_TIMESTAMP()""", (rid,))
                row = cur.fetchone()
                data = row[0] if row else None
        if not data:
            raise HTTPException(410, "执行快照已过期")
        return json.loads(data)

    def remove(self, rid):
        if not self.db:
            self.r.delete(self.key(rid) + ":snapshot")
        else:
            with self.db.cursor() as cur:
                cur.execute("DELETE FROM agent_run_snapshots WHERE run_id=%s", (rid,))

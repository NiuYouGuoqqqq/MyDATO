"""Token-scoped local API. Start with uvicorn data_agent.api.main:app --app-dir src."""
import asyncio
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from .runs import Runs
from data_agent.access import identities

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from data_agent.agent.runtime import Agent, AgentError
from data_agent.agent.mysql_memory import MySQLSaver, mysql_memory
from data_agent.config import DatabaseSettings, ModelSettings
from data_agent.llm.client import ChatClient, ModelError
from data_agent.tools import build_registry


class ServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)
    data_agent_redis_url: SecretStr | None = None
    data_agent_api_token: SecretStr | None = Field(default=None, min_length=24)
    data_agent_rbac_file: Path | None = None


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=4000)
    thread_id: str = Field(min_length=1, max_length=255, pattern=r"^[^\x00-\x1f]+$")


def create_app(agent: Agent | None = None, token: str | None = None, *, redis_client=None):
    def backend(url=None):
        client = redis_client
        if client is None:
            if url:
                from redis import Redis
                client = Redis.from_url(url.get_secret_value(), decode_responses=True,
                                        socket_connect_timeout=3, socket_timeout=5)
            else:
                from fakeredis import FakeRedis
                client = FakeRedis(decode_responses=True)
        client.ping()
        return client

    def register(app, value, instance, client):
        saver = instance.memory.saver
        runs = Runs(instance, client, saver.db if isinstance(saver, MySQLSaver) else None)
        app.state.accounts.append((f"Bearer {value}".encode(), runs))
        if agent is not None and token:
            app.state.runs = runs

    @asynccontextmanager
    async def lifespan(app):
        app.state.accounts = []
        if agent is not None and token:
            register(app, token, agent, backend())
            yield
            return
        service = ServiceSettings(_env_file=".env")
        model = ModelSettings(_env_file=".env")
        db = DatabaseSettings(_env_file=".env")
        if service.data_agent_rbac_file is not None:
            users = list(identities(service.data_agent_rbac_file, db))
        elif service.data_agent_api_token:
            users = [(service.data_agent_api_token, "local", db)]
        else:
            raise ValueError("需要配置访问令牌或 RBAC 文件")
        shared = backend(service.data_agent_redis_url)
        with OpenAI(api_key=model.openai_api_key.get_secret_value(), base_url=model.openai_base_url or None,
                    timeout=45, max_retries=1) as client:
            for secret, user, scoped in users:
                saver, memory = mysql_memory(scoped, model, user) or (None, None)
                instance = Agent(ChatClient(client, model.data_agent_model), build_registry(settings=scoped),
                                 max_steps=12, checkpointer=saver, long_term=memory)
                if not memory and user != "local":
                    instance.memory.scope = user
                register(app, secret.get_secret_value(), instance, shared)
            yield

    app = FastAPI(title="DataAgent", lifespan=lifespan)

    def authorize(authorization: str = Header(default="")) -> Runs:
        for expected, runs in app.state.accounts:
            if secrets.compare_digest(authorization.encode(), expected):
                return runs
        raise HTTPException(status_code=401, detail="需要有效的访问令牌")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/agent/threads")
    def threads(runs: Runs = Depends(authorize)):
        memory = runs.agent.memory
        if not isinstance(memory.saver, MySQLSaver):
            return []
        return memory.saver.recent(memory.scope)

    @app.get("/agent/history")
    def history(thread_id: str, runs: Runs = Depends(authorize)):
        if not thread_id.strip() or len(thread_id) > 255:
            raise HTTPException(status_code=422, detail="会话标识无效")
        return runs.agent.memory.history(thread_id)

    @app.post("/agent/query")
    def query(body: Question, runs: Runs = Depends(authorize)):
        try:
            with runs.session(body.thread_id):
                return runs.agent.run_report(body.question, thread_id=body.thread_id)
        except (AgentError, ModelError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/agent/runs")
    def start(body: Question, runs: Runs = Depends(authorize)):
        return runs.start(body.thread_id, body.question)

    def valid(rid):
        if not re.fullmatch("[0-9a-f]{32}", rid):
            raise HTTPException(404, "任务不存在")
        return rid

    @app.get("/agent/runs/{rid}")
    def info(rid: str, runs: Runs = Depends(authorize)):
        return runs.info(valid(rid))

    @app.post("/agent/runs/{rid}/stop")
    def stop(rid: str, runs: Runs = Depends(authorize)):
        return runs.stop(valid(rid))

    @app.post("/agent/runs/{rid}/resume")
    def resume(rid: str, runs: Runs = Depends(authorize)):
        data = info(rid, runs)
        return runs.start(data["thread_id"], data["question"], rid)

    def subscribe(rid, cursor, runs):
        info(rid, runs)
        if not re.fullmatch(r"[0-9]{1,19}-[0-9]{1,19}", cursor):
            raise HTTPException(422, "事件游标无效")

        async def generate():
            nonlocal cursor
            while True:
                batches = await asyncio.to_thread(runs.read, rid, cursor)
                if not batches:
                    status = await asyncio.to_thread(runs.r.hget, runs.key(rid), "status")
                    if status not in ("running", "stopping"):
                        # An event may have committed between XREAD timeout and HGET.
                        pending = await asyncio.to_thread(runs.r.xrange, runs.key(rid) + ":events",
                                                          min="(" + cursor, count=1)
                        if not pending:
                            return
                        continue
                    yield ": heartbeat\n\n"
                for _, entries in batches:
                    for cursor, item in entries:
                        name = item["event"]
                        yield f"event: {name}\nid: {cursor}\ndata: {item['data']}\n\n"
                        if name == "done":
                            return

        return StreamingResponse(generate(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/agent/runs/{rid}/stream")
    def stream(rid: str, last_event_id: str = Header("0-0"), runs: Runs = Depends(authorize)):
        return subscribe(rid, last_event_id, runs)

    @app.post("/agent/stream")
    def legacy(body: Question, runs: Runs = Depends(authorize)):
        return subscribe(start(body, runs)["run_id"], "0-0", runs)

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("web"), html=True), name="web")
    return app


app = create_app()

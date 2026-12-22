"""Single-operator local API. Start with uvicorn data_agent.api.main:app --app-dir src."""
import asyncio
import json
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event
from time import perf_counter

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
    data_agent_api_token: SecretStr = Field(min_length=24)


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=4000)
    thread_id: str = Field(min_length=1, max_length=255, pattern=r"^[^\x00-\x1f]+$")


def event(name: str, payload: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def create_app(agent: Agent | None = None, token: str | None = None):
    @asynccontextmanager
    async def lifespan(app):
        if agent is not None and token:
            app.state.agent, app.state.token = agent, token
            yield
            return
        service = ServiceSettings(_env_file=".env")
        app.state.token = service.data_agent_api_token.get_secret_value()
        model = ModelSettings(_env_file=".env")
        db = DatabaseSettings(_env_file=".env")
        with OpenAI(api_key=model.openai_api_key.get_secret_value(), base_url=model.openai_base_url or None,
                    timeout=45, max_retries=1) as client:
            saver, memory = mysql_memory(db, model) or (None, None)
            app.state.agent = Agent(ChatClient(client, model.data_agent_model), build_registry(settings=db),
                                    max_steps=12, checkpointer=saver, long_term=memory)
            yield

    app = FastAPI(title="DataAgent", lifespan=lifespan)

    def authorize(authorization: str = Header(default="")):
        if not secrets.compare_digest(authorization.encode(), f"Bearer {app.state.token}".encode()):
            raise HTTPException(status_code=401, detail="需要有效的访问令牌")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/agent/threads", dependencies=[Depends(authorize)])
    def threads():
        memory = app.state.agent.memory
        if not isinstance(memory.saver, MySQLSaver):
            return []
        return memory.saver.recent(memory.scope)

    @app.get("/agent/history", dependencies=[Depends(authorize)])
    def history(thread_id: str):
        if not thread_id.strip() or len(thread_id) > 255:
            raise HTTPException(status_code=422, detail="会话标识无效")
        return app.state.agent.memory.history(thread_id)

    @app.post("/agent/query", dependencies=[Depends(authorize)])
    def query(body: Question):
        try:
            return app.state.agent.run_report(body.question, thread_id=body.thread_id)
        except (AgentError, ModelError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/agent/stream", dependencies=[Depends(authorize)])
    async def stream(body: Question):
        async def generate():
            queue = asyncio.Queue()
            loop = asyncio.get_running_loop()
            stopped = Event()
            started = perf_counter()

            def trace(message):
                if stopped.is_set():
                    raise AgentError("客户端已断开")
                loop.call_soon_threadsafe(queue.put_nowait, ("progress", {"message": message}))

            async def worker():
                try:
                    report = await asyncio.to_thread(app.state.agent.run_report, body.question,
                                                     trace, thread_id=body.thread_id)
                    await queue.put(("report", report.model_dump(mode="json")))
                except (AgentError, ModelError) as exc:
                    await queue.put(("error", {"message": str(exc)}))
                except Exception as exc:
                    logging.error("Agent stream failed (%s)", type(exc).__name__)
                    await queue.put(("error", {"message": "任务执行失败"}))
                finally:
                    await queue.put(("done", {"elapsed_ms": round((perf_counter()-started)*1000)}))

            task = asyncio.create_task(worker())
            try:
                yield event("start", {"thread_id": body.thread_id})
                while True:
                    try:
                        name, data = await asyncio.wait_for(queue.get(), timeout=10)
                    except asyncio.TimeoutError:
                        yield ": heartbeat\n\n"
                        continue
                    yield event(name, data)
                    if name == "done":
                        break
            finally:
                stopped.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        return StreamingResponse(generate(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("web"), html=True), name="web")
    return app


app = create_app()

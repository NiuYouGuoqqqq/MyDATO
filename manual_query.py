"""从项目根目录运行 .venv/bin/python manual_query.py，或在 PyCharm 中直接运行。"""
import argparse
import json
import sqlite3
import sys
from contextlib import ExitStack, closing
from pathlib import Path

import pymysql

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from data_agent.tools import build_registry
from data_agent.config import DatabaseSettings, ModelSettings
from data_agent.query.executor import bounded_sql, read_result, execute_sql
from data_agent.query.sql_guard import SQLValidationError, validate_sql


def sample_db():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE orders (id INTEGER PRIMARY KEY, amount INTEGER, status TEXT, paid_at TEXT);
        INSERT INTO orders VALUES
            (1, 10000, 'paid', '2026-01-01'),
            (2, 2500, 'paid', '2026-01-02'),
            (3, 999, 'cancelled', NULL);
        PRAGMA query_only = ON;
    """)
    return db


def sample_query(db, sql):
    checked, limit = bounded_sql(sql, 100)
    with closing(db.cursor()) as cursor:
        return read_result(cursor, sql, checked, limit)


def make_registry(db, settings):
    if db is None:
        return build_registry(settings=settings)
    return build_registry(lambda sql: sample_query(db, sql))


def tool_console(db=None, settings=None):
    from data_agent.reporting.evidence import current_report, Report
    token = current_report.set(Report(question=""))
    try:
        _tool_loop(db, settings)
    finally:
        current_report.reset(token)


def _tool_loop(db, settings):
    registry = make_registry(db, settings)
    print('输入工具名和 JSON 参数，例如 describe_table {"table_name":"orders"}')
    print("可用工具", ", ".join(item["function"]["name"] for item in registry.schemas()))
    print("输入 schemas 查看工具定义，q 退出")
    if settings:
        print("输入 refresh 刷新 MySQL 表结构和 YAML 指标")
    while True:
        try:
            line = input("Tool> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if line in {"q", "quit", "exit"}:
            break
        if not line:
            continue
        parts = line.split(maxsplit=1)
        if line == "refresh" and settings:
            try:
                result = {"tables": sorted(settings.catalog.get(refresh=True).tables)}
            except pymysql.MySQLError as error:
                print("刷新失败", type(error).__name__)
                continue
        elif line == "schemas":
            result = registry.schemas()
        else:
            result = registry.execute(parts[0], parts[1] if len(parts) > 1 else "{}")
        print(json.dumps(result, ensure_ascii=False, indent=2))


def agent_console(db=None, settings=None, *, session=None, user="local"):
    from langgraph.store.memory import InMemoryStore
    from data_agent.agent.long_term import LongTermMemory
    from data_agent.agent.mysql_memory import mysql_memory, session_key
    from openai import OpenAI
    from data_agent.agent.runtime import Agent, AgentError
    from data_agent.tools.todo import format_task
    from data_agent.llm.client import ChatClient, ModelError

    from pydantic import ValidationError

    try:
        config = ModelSettings(_env_file=Path(__file__).resolve().with_name(".env"))
    except ValidationError as exc:
        fields = ", ".join(str(issue["loc"][0]).upper() for issue in exc.errors(include_input=False))
        raise SystemExit(f"请在项目根目录 .env 或环境变量中检查 {fields}") from None
    model = config.data_agent_model
    print("问题、历史问答和工具结果将发送给配置的模型服务。")
    print("/plan 问题 提示模型先建清单，/tasks 查看最近成功返回的任务清单")
    print("/history 最近问答，/summary 早期摘要，/clear 清空当前会话，q 退出")
    print("/remember 名称=内容 保存偏好，/memories 查看长期记忆，/forget 键名 删除，/forget-all 清空长期记忆")
    print("相关偏好和历史查询方法会作为参考发送给模型。")
    with ExitStack() as stack:
        saver = None
        thread_id = "local"
        backend = mysql_memory(settings, config, user, Path(__file__).resolve().with_name(".env")) if settings else None
        if backend:
            saver, memory = backend
            thread_id = session or "local"
            if len(thread_id) > 255:
                raise SystemExit("MySQL 会话名最多 255 个字符")
            print(f"MySQL 持久化会话 {thread_id}，保存最近问答、摘要与长期记忆。")
        elif session:
            from langgraph.checkpoint.sqlite import SqliteSaver
            from langgraph.store.sqlite import SqliteStore

            directory = Path(__file__).resolve().parent / ".dataagent"
            directory.mkdir(mode=0o700, exist_ok=True)
            saver = stack.enter_context(SqliteSaver.from_conn_string(str(directory / "sessions.sqlite")))
            store = stack.enter_context(SqliteStore.from_conn_string(str(directory / "memory.sqlite")))
            store.setup()
            thread_id = session_key(session, settings, config)
            print(f"持久化会话 {session}，问答以明文保存在本机。")
        else:
            store = InMemoryStore()
            print("临时会话，退出后不保留。")
        if not backend:
            memory = LongTermMemory(store, user, session_key("", settings, config))
        client = stack.enter_context(OpenAI(api_key=config.openai_api_key.get_secret_value(),
                                           base_url=config.openai_base_url or None,
                                           timeout=45, max_retries=1))
        agent = Agent(ChatClient(client, model), make_registry(db, settings),
                      checkpointer=saver, long_term=memory)
        while True:
            try:
                question = input("Agent> ").strip()
                if question.lower() in {"q", "quit", "exit"}:
                    break
                if question == "/clear":
                    agent.memory.clear(thread_id)
                    print("已清空当前会话")
                elif question == "/tasks":
                    tasks = agent.memory.tasks(thread_id)
                    if not tasks:
                        print("上一次完成的提问没有任务计划")
                    for task in tasks:
                        print(format_task(task))
                elif question == "/plan":
                    print("用法 /plan 按地区和品类分别统计营收")
                elif question == "/summary":
                    print(agent.memory.summary(thread_id) or "暂无早期摘要")
                elif question == "/memories":
                    print(json.dumps(memory.items(), ensure_ascii=False, indent=2))
                elif question == "/forget-all":
                    memory.clear()
                    print("已清空当前用户与数据源的长期记忆，不影响会话历史")
                elif question.startswith("/remember"):
                    key, sep, value = question.removeprefix("/remember").strip().partition("=")
                    if not sep:
                        print("用法 /remember 金额单位=万元")
                        continue
                    try:
                        memory.remember(key.strip(), value)
                        print("已保存偏好")
                    except ValueError as error:
                        print(error)
                elif question.startswith("/forget"):
                    key = question.removeprefix("/forget").strip()
                    if not key:
                        print("用法 /forget pref:金额单位")
                        continue
                    memory.forget(key)
                    print("已移除指定记忆")
                elif question == "/history":
                    history = agent.memory.history(thread_id)
                    if not history:
                        print("暂无历史问答")
                    for message in history:
                        print(message["role"], message["content"])
                elif question:
                    print(agent.run_report(question, trace=print, thread_id=thread_id).markdown())
            except (EOFError, KeyboardInterrupt):
                break
            except (AgentError, ModelError) as error:
                print("运行失败", error)


def demo(db, *, planned=False):
    from data_agent.agent.runtime import Agent
    from data_agent.llm.client import Function, ToolCall, Turn

    class ScriptedModel:
        def chat(self, messages, tools):
            results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            index = len(results)
            if results and not results[-1]["ok"]:
                return Turn(content=results[-1]["error"]["message"])
            actions = [
                ("list_tables", {}),
                ("describe_table", {"table_name": "orders"}),
                ("get_metric", {"metric_name": "revenue"}),
            ]
            if planned:
                first = {"description": "统计已支付总金额", "status": "in_progress"}
                second = {"description": "按支付时间列出明细", "status": "pending", "depends_on": [1]}
                actions.insert(0, ("todoWrite", {"todos": [first, second]}))
            if index < len(actions):
                name, args = actions[index]
            elif index == len(actions):
                data = results[-1]["data"]
                sql = f"SELECT {data['expression']} AS revenue FROM {data['table']} WHERE {data['filter']}"
                name, args = "query_sql", {"sql": sql}
            else:
                total = results[len(actions)]["data"]["rows"][0]["revenue"]
                if not planned:
                    return Turn(content=f"已支付订单总金额为 {total}。")
                first.update(status="completed", evidence_ids=["E1"])
                if index == 5:
                    second.update(status="in_progress")
                    name, args = "todoWrite", {"todos": [first, second]}
                elif index == 6:
                    name = "query_sql"
                    args = {"sql": "SELECT id, amount FROM orders WHERE status='paid' ORDER BY paid_at, id LIMIT 20"}
                elif index == 7:
                    second.update(status="completed", evidence_ids=["E2"])
                    name, args = "todoWrite", {"todos": [first, second]}
                else:
                    return Turn(content=f"已支付总金额 {total}，明细 {results[6]['data']['rows']}")
            function = Function(name=name, arguments=json.dumps(args))
            return Turn(tool_calls=[ToolCall(id=f"demo_{index}", function=function)])

    question = "先查已支付总金额，再按支付时间列出明细" if planned else "已支付订单的总金额是多少？"
    print("离线演示，模型回复由脚本模拟。", question)
    print(Agent(ScriptedModel(), make_registry(db, None)).run(question, trace=print))


def console(db=None, settings=None):
    print("每次输入一行 SQL，输入 q 退出。")
    print("示例  SELECT SUM(amount) AS revenue FROM orders WHERE status = 'paid';")
    while True:
        try:
            sql = input("SQL> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if sql.lower() in {"q", "quit", "exit"}:
            break
        if not sql:
            continue
        try:
            if db is None:
                result = execute_sql(sql, settings)
            else:
                checked = validate_sql(sql)
                print("校验通过", checked)
                result = sample_query(db, sql)
            print(result.model_dump_json(indent=2))
        except SQLValidationError as error:
            print("已拦截", error)
        except (sqlite3.Error, pymysql.MySQLError, ValueError) as error:
            print("执行失败", error)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="手动测试 SQL 校验与查询")
    parser.add_argument("--mysql", action="store_true", help="使用环境变量配置的真实 MySQL")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--agent", action="store_true", help="使用模型和工具回答自然语言问题")
    modes.add_argument("--demo-plan", action="store_true", help="离线演示规划、任务依赖和进度")
    modes.add_argument("--demo", action="store_true", help="离线演示固定问题的工具调用")
    modes.add_argument("--tools", action="store_true", help="交互式调用 Agent 工具")
    parser.add_argument("--session", type=str.strip, help="持久化会话名，配合 --agent 使用")
    parser.add_argument("--user", type=str.strip, default="local", help="本地记忆用户标识，默认 local")
    options = parser.parse_args()
    if not options.user:
        parser.error("--user 不能为空")
    if options.session is not None and (not options.agent or not options.session):
        parser.error("--session 需要 --agent 和非空会话名")
    if (options.demo or options.demo_plan) and options.mysql:
        parser.error("离线演示仅使用 SQLite 示例库")
    run = tool_console if options.tools else console
    if options.agent:
        from functools import partial
        run = partial(agent_console, session=options.session, user=options.user)
    if options.demo or options.demo_plan:
        from functools import partial
        run = partial(demo, planned=options.demo_plan)
    if options.mysql:
        from pydantic import ValidationError
        from pydantic_settings import SettingsError
        try:
            settings = DatabaseSettings(_env_file=Path(__file__).resolve().with_name(".env"))
        except (ValidationError, SettingsError):
            raise SystemExit("请检查 .env 中 DATA_AGENT_DB_ 配置，参见 .env.example") from None
        print(f"MySQL 只读查询  {settings.host}:{settings.port}/{settings.database}")
        run(settings=settings)
    else:
        print("SQLite 内存示例库，含 3 条 orders 数据。部分 MySQL 语法可能无法执行。")
        with closing(sample_db()) as db:
            run(db=db)

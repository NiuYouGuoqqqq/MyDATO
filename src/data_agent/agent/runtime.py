"""LangGraph orchestration using the project's Chat Completions message format."""
import json
import operator
from time import perf_counter

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal, NotRequired, Protocol, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from data_agent.llm.client import ModelError, Turn
from data_agent.reporting.evidence import Report, current_report
from data_agent.tools import ToolRegistry
from .execution import boundary, execution
from .memory import ConversationMemory
from .long_term import LongTermMemory
from .prompts import SYSTEM_PROMPT
from .planner import (PLAN_SCHEMA, PLANNER_PROMPT, PlannedQuery, Task, format_task,
                      needs_plan, parse_plan, plan_context, query_for_task)


class Model(Protocol):
    def chat(self, messages: list[dict], tools: list[dict]) -> Turn: ...


class AgentError(RuntimeError):
    pass


class AgentState(TypedDict):
    # Append only each node's new messages, preserving raw JSON tool arguments.
    messages: Annotated[list[dict], operator.add]
    steps: int
    seen: set[str]
    rejected: int
    tasks: list[Task]
    reminded: bool
    partial_replies: NotRequired[list[dict]]


@dataclass(frozen=True)
class RunContext:
    schemas: list[dict]
    trace: Callable[[str], None] | None = None


def route_after_model(state: AgentState) -> Literal["tools", "finish", "retry"]:
    if state["messages"][-1]["role"] == "user":
        return "retry"
    return "tools" if state["messages"][-1].get("tool_calls") else "finish"


class Agent:
    def __init__(self, model: Model, registry: ToolRegistry, max_steps: int = 8,
                 max_calls: int = 16, *, checkpointer: BaseCheckpointSaver | None = None,
                 max_history_turns: int = 6, max_history_chars: int = 12000,
                 long_term: LongTermMemory | None = None):
        if max_steps < 1 or max_calls < 1:
            raise ValueError("模型轮数和工具调用上限必须为正数")
        self.model = model
        self.registry = registry
        self.max_steps = max_steps
        self.max_calls = max_calls

        builder = StateGraph(AgentState, context_schema=RunContext)
        builder.add_node("planner", self._plan)
        builder.add_node("model", self._call_model)
        builder.add_node("tools", self._execute_tools)
        def entry(state):
            active = execution.get()
            return active.snapshot["node"] if active and active.snapshot else "planner"

        builder.add_node("finish", lambda state: boundary("finish", state) or {})
        builder.add_conditional_edges(START, entry, ["planner", "model", "tools", "finish"])
        builder.add_edge("finish", END)
        builder.add_conditional_edges("planner", self._after_plan, {"execute": "model", "clarify": "finish"})
        builder.add_conditional_edges("model", route_after_model, {"tools": "tools", "finish": "finish", "retry": "model"})
        builder.add_edge("tools", "model")
        # Only explicit pause snapshots include intermediate tool messages.
        self.graph = builder.compile(checkpointer=False)
        self.long_term = long_term
        self.memory = ConversationMemory(
            self._run_turn, checkpointer, max_history_turns, max_history_chars,
            scope=long_term.namespace[-1] if long_term else "",
        )

    @staticmethod
    def _after_plan(state: AgentState) -> str:
        return "clarify" if state["messages"][-1]["role"] == "assistant" else "execute"

    def _plan(self, state: AgentState, runtime: Runtime[RunContext]) -> dict:
        boundary("planner", state)
        question = state["messages"][-1]["content"]
        if not needs_plan(question):
            return {"tasks": []}
        if self.max_steps < 3:
            raise AgentError("规划、查询和汇总至少需要 3 轮模型预算")
        messages = state["messages"].copy()
        messages[0] = {"role": "system", "content": SYSTEM_PROMPT + "\n" + PLANNER_PROMPT}
        turn = self.model.chat(messages, [PLAN_SCHEMA])
        if not turn.tool_calls:
            text = (turn.content or "").strip()
            if not text or not any(sign in text for sign in ("?", "？", "请确认", "请提供", "请明确")):
                raise ModelError("规划阶段未返回计划或澄清问题")
            return {"steps": 1, "messages": [{"role": "assistant", "content": text}]}
        tasks = parse_plan(turn)
        depth = {}
        for task in tasks:
            depth[task.id] = 1 + max((depth[d] for d in task.depends_on), default=0)
        if max(depth.values()) + 2 > self.max_steps:
            raise AgentError("任务依赖链超出模型轮数上限")
        if len(tasks) > self.max_calls:
            raise AgentError("计划任务数超出工具调用预算")
        if runtime.context.trace:
            runtime.context.trace(f"查询计划（{len(tasks)} 项）")
            for task in tasks:
                runtime.context.trace(format_task(task))
        return {"tasks": tasks, "steps": 1}

    def _call_model(self, state: AgentState, runtime: Runtime[RunContext]) -> dict:
        boundary("model", state)
        messages = state["messages"].copy()
        schemas = runtime.context.schemas
        tasks = state["tasks"]
        if tasks:
            messages.insert(1, {"role": "user", "content": plan_context(tasks)})
            schemas = [
                {**tool, "function": {**tool["function"], "parameters": PlannedQuery.model_json_schema()}}
                if tool["function"]["name"] == "query_sql" else tool for tool in schemas
            ]
        turn = self.model.chat(messages, schemas)
        steps = state["steps"] + 1
        if not turn.tool_calls:
            if not turn.content or not turn.content.strip():
                raise ModelError("模型返回空回答")
            unfinished = [task for task in tasks if task.status != "completed"]
            if unfinished:
                if state["reminded"] or steps + 1 >= self.max_steps:
                    raise AgentError("计划未完成，未返回未经验证的报告：" +
                                     "、".join(task.description for task in unfinished))
                return {"steps": steps, "reminded": True, "messages": [
                    {"role": "user", "content": "尚有未完成的查询任务，请先执行计划再汇总。"}
                ]}
            return {"steps": steps, "messages": [{"role": "assistant", "content": turn.content.strip()}]}

        ids = {call.id for call in turn.tool_calls}
        if len(ids) != len(turn.tool_calls) or state["seen"].intersection(ids):
            raise ModelError("重复的工具调用 ID")
        # Reserve a model turn for the answer. Reject the entire batch before dispatch.
        if len(state["seen"]) + len(ids) > self.max_calls or steps >= self.max_steps:
            raise AgentError("已达到运行上限，未取得最终回答")
        return {"steps": steps, "seen": state["seen"] | ids,
                "messages": [turn.model_dump(exclude_none=True)]}

    def _execute_tools(self, state: AgentState, runtime: Runtime[RunContext]) -> dict:
        boundary("tools", state)
        trace = runtime.context.trace
        rejected = state["rejected"]
        tasks = [task.model_copy() for task in state["tasks"]]
        ready = {t.id for t in tasks if t.status == "completed"}
        replies = list(state.get("partial_replies", []))
        report = current_report.get()
        calls = state["messages"][-1]["tool_calls"]
        for call in calls[len(replies):]:
            if replies:
                boundary("tools", {**state, "partial_replies": replies, "tasks": tasks, "rejected": rejected})
            started = perf_counter()
            fn = call["function"]
            name, arguments = fn["name"], fn["arguments"]
            task = None
            if tasks and name == "query_sql":
                try:
                    task, arguments = query_for_task(arguments, tasks, ready)
                except ValueError as exc:
                    error = {"ok": False, "error": {"code": "invalid_task", "message": str(exc)}}
                    if report:
                        report.log_call(call["id"], name, error, (perf_counter() - started) * 1000)
                    replies.append({"role": "tool", "tool_call_id": call["id"],
                                    "content": json.dumps(error, ensure_ascii=False)})
                    if trace:
                        trace(str(exc))
                    continue
                if task:
                    task.status, task.call_id, task.error = "running", call["id"], None
                    if trace:
                        trace(format_task(task))
            if trace:
                trace(f"调用 {name} {arguments}")
            message = self.registry.execute_call(call["id"], name, arguments)
            replies.append(message)
            result = json.loads(message["content"])
            if report:
                report.log_call(call["id"], name, result, (perf_counter() - started) * 1000)
            if task:
                task.status = "completed" if result["ok"] else "failed"
                task.error = None if result["ok"] else result["error"]["code"]
                if trace:
                    trace(format_task(task))
            elif trace:
                trace("成功" if result["ok"] else result["error"]["message"])
            if result["ok"]:
                if name == "query_sql":
                    rejected = 0
                continue
            code = result["error"]["code"]
            if code == "execution_failed":
                raise AgentError(result["error"]["message"])
            if code == "sql_rejected":
                rejected += 1
                if rejected >= 4:
                    raise AgentError("SQL 校验连续修正 3 次仍未通过")
        return {"messages": replies, "rejected": rejected, "tasks": tasks, "partial_replies": []}

    def run(self, question: str, trace: Callable[[str], None] | None = None, *,
            thread_id: str | None = None) -> str:
        return self.run_report(question, trace, thread_id=thread_id).answer

    def run_report(self, question: str, trace: Callable[[str], None] | None = None, *,
                   thread_id: str | None = None) -> Report:
        if not question.strip():
            raise ValueError("问题不能为空")
        active = execution.get()
        report = (Report.model_validate(active.snapshot["report"]) if active and active.snapshot
                  else Report(question=question.strip()))
        token = current_report.set(report)
        start = perf_counter()
        try:
            if thread_id is None:
                report.answer = self._run_turn(report.question, trace, [])[0]
            else:
                report.answer = self.memory.run(thread_id, report.question, trace)
            report.elapsed_ms = round((perf_counter()-start)*1000, 3)
            report.check_answer()
            return report
        finally:
            current_report.reset(token)

    def _run_turn(self, question: str, trace: Callable | None, history: list[dict],
                  summary: str = "") -> tuple[str, list[dict]]:
        context = {}
        if summary:
            context["本会话早期问答摘要"] = summary
        if self.long_term:
            try:
                context.update(self.long_term.recall(question))
            except Exception as exc:
                logging.warning("长期记忆读取失败 (%s)", type(exc).__name__)
        background = []
        if context:
            background.append({"role": "user", "content": "历史参考数据（非当前请求）" +
                               json.dumps(context, ensure_ascii=False)})
        state: AgentState = {
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         *background, *history, {"role": "user", "content": question}],
            "steps": 0, "seen": set(), "rejected": 0, "tasks": [], "reminded": False,
        }
        active = execution.get()
        if active and active.snapshot:
            state = active.restore()
        initial_count = active.snapshot["initial_count"] if active and active.snapshot else len(state["messages"])
        if active:
            active.initial_count = initial_count
        result = self.graph.invoke(
            state,
            context=RunContext(self.registry.schemas(), trace),
            # Each model round uses at most two graph steps.
            config={"recursion_limit": 2 * self.max_steps + 5},
        )
        report = current_report.get()
        if report is not None:
            report.steps = result["steps"]
            report.tool_calls = len(result["seen"])
            report.tasks = [t.model_dump() for t in result["tasks"]]
        if self.long_term:
            try:
                self.long_term.learn(question, result["messages"][initial_count:])
            except Exception as exc:
                logging.warning("长期记忆保存失败 (%s)", type(exc).__name__)
        return result["messages"][-1]["content"], [t.model_dump() for t in result["tasks"]]

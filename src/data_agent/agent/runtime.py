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
from data_agent.tools.todo import format_task
from .context import model_messages
from .execution import boundary, execution
from .memory import ConversationMemory
from .long_term import LongTermMemory
from .prompts import FINAL_PROMPT, SYSTEM_PROMPT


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
    reminded: bool
    partial_replies: NotRequired[list[dict]]


@dataclass(frozen=True)
class AgentProfile:
    """Internal execution policy. The backend registry alone grants tool access."""
    system_prompt: str = SYSTEM_PROMPT
    memory: bool = True
    sql_final_prompt: str | None = None
    batch_limit: int | None = None
    final_tool: str | None = None
    validate_answer: Callable[[str], bool] | None = None


@dataclass(frozen=True)
class RunContext:
    schemas: list[dict]
    trace: Callable[[str], None] | None = None


def route_after_agent(state: AgentState) -> Literal["tools", "finish", "retry"]:
    if state["messages"][-1]["role"] == "user":
        return "retry"
    return "tools" if state["messages"][-1].get("tool_calls") else "finish"


def route_after_tools(state: AgentState) -> Literal["finish", "agent"]:
    return "finish" if state["messages"][-1]["role"] == "assistant" else "agent"


class Agent:
    def __init__(self, model: Model, registry: ToolRegistry, max_steps: int = 100,
                 max_calls: int | None = None, *, checkpointer: BaseCheckpointSaver | None = None,
                 max_history_turns: int = 6, max_history_chars: int = 12000,
                 long_term: LongTermMemory | None = None, profile: AgentProfile = AgentProfile()):
        if max_steps < 1 or (max_calls is not None and max_calls < 1):
            raise ValueError("模型轮数和工具调用上限必须为正数")
        self.profile = profile
        if not profile.memory and (long_term is not None or checkpointer is not None):
            raise ValueError("无状态任务不能配置会话存储")
        self.model = model
        self.registry = registry
        self.max_steps = max_steps
        self.max_calls = max_calls

        builder = StateGraph(AgentState, context_schema=RunContext)
        builder.add_node("agent", self._agent)
        builder.add_node("tools", self._execute_tools)
        builder.add_node("finish", lambda state: boundary("finish", state) or {})

        def entry(state):
            active = execution.get()
            node = active.snapshot["node"] if active and active.snapshot else "agent"
            return "agent" if node in ("planner", "model") else node

        builder.add_conditional_edges(START, entry, ["agent", "tools", "finish"])
        builder.add_conditional_edges("agent", route_after_agent,
                                      {"tools": "tools", "finish": "finish", "retry": "agent"})
        if profile.final_tool:
            builder.add_conditional_edges("tools", route_after_tools, ["finish", "agent"])
        else:
            builder.add_edge("tools", "agent")
        builder.add_edge("finish", END)
        # Only explicit pause snapshots include intermediate tool messages.
        self.graph = builder.compile(checkpointer=False)
        self.long_term = long_term
        self.memory = ConversationMemory(
            self._run_turn, checkpointer, max_history_turns, max_history_chars,
            scope=long_term.namespace[-1] if long_term else "",
        ) if profile.memory else None

    def _agent(self, state: AgentState, runtime: Runtime[RunContext]) -> dict:
        boundary("agent", state)
        messages = model_messages(state["messages"])
        report = current_report.get()
        remaining = self.max_steps - state["steps"]
        last_turn = remaining <= 1
        schemas = [] if last_turn else self.registry.for_turn(runtime.context.schemas, report)
        prompt = self.profile.system_prompt
        if last_turn:
            prompt = self.profile.sql_final_prompt or FINAL_PROMPT
        elif not self.profile.sql_final_prompt and remaining <= 3:
            prompt += f"\n仅余 {remaining-1} 轮可调用工具，之后必须回答。优先核对证据、更新清单，勿扩展任务。"
        messages[0] = {"role": "system", "content": prompt}
        turn = self.model.chat(messages, schemas)
        steps = state["steps"] + 1
        if not turn.tool_calls:
            if not turn.content or not turn.content.strip():
                raise ModelError("模型返回空回答")
            if self.profile.validate_answer and not self.profile.validate_answer(turn.content):
                if last_turn or state["reminded"]:
                    raise ModelError("模型最终输出格式无效")
                return {"steps": steps, "reminded": True, "messages": [
                    {"role": "user", "content": "Return only the requested final answer in the required format. No tool markup."}
                ]}
            if any(
                    token in turn.content for token in ("<｜｜DSML｜｜", "<||DSML||")):
                if last_turn or state["reminded"]:
                    raise ModelError("模型输出了无效的工具标记")
                return {"steps": steps, "reminded": True, "messages": [
                    {"role": "user", "content": "请通过结构化工具接口调用工具，或根据已取得的证据直接回答。"}
                ]}
            unfinished = [task for task in report.tasks
                          if task["status"] in ("pending", "in_progress", "running")] if report else []
            if unfinished and last_turn:
                # Preserve the outstanding items. Never infer success from reaching the deadline.
                report.warnings.append("达到轮数上限，未确认完成：" +
                                       "、".join(task["description"] for task in unfinished))
                turn.content = turn.content.strip() + "\n\n" + report.warnings[-1]
            elif unfinished:
                if state["reminded"] and remaining > 2:
                    raise AgentError("计划未完成，未返回未经验证的报告：" +
                                     "、".join(task["description"] for task in unfinished))
                if remaining == 2:
                    return {"steps": steps, "messages": [
                        {"role": "user", "content": "最后一轮请说明已完成的部分和未能验证的事项。"}
                    ]}
                return {"steps": steps, "reminded": True, "messages": [
                    {"role": "user", "content": "请先完成剩余任务并用 todoWrite 更新完整清单。无法完成的项标记 failed 并说明原因。"}
                ]}
            return {"steps": steps, "messages": [{"role": "assistant", "content": turn.content.strip()}]}

        ids = {call.id for call in turn.tool_calls}
        if len(ids) != len(turn.tool_calls) or state["seen"].intersection(ids):
            raise ModelError("重复的工具调用 ID")
        # Reserve a model turn for the answer. Reject the entire batch before dispatch.
        if self.profile.batch_limit and len(ids) > self.profile.batch_limit:
            raise AgentError("单轮工具调用超出上限")
        if last_turn or (self.max_calls is not None and len(state["seen"]) + len(ids) > self.max_calls):
            raise AgentError("已达到运行上限，未取得最终回答")
        return {"steps": steps, "seen": state["seen"] | ids,
                "messages": [turn.model_dump(exclude_none=True)]}

    def _execute_tools(self, state: AgentState, runtime: Runtime[RunContext]) -> dict:
        boundary("tools", state)
        trace = runtime.context.trace
        rejected = state["rejected"]
        replies = list(state.get("partial_replies", []))
        report = current_report.get()
        calls = state["messages"][-1]["tool_calls"]
        for call in calls[len(replies):]:
            if replies:
                boundary("tools", {**state, "partial_replies": replies, "rejected": rejected})
            started = perf_counter()
            fn = call["function"]
            name, arguments = fn["name"], fn["arguments"]
            if trace:
                trace(f"调用 {name} {arguments}")
            if name == self.profile.final_tool and len(calls) != 1:
                message = dict(role="tool", tool_call_id=call["id"], content=json.dumps({
                    "ok": False, "error": {"code": "mixed_submission", "message": "Submit alone after inspecting results."}}))
            else:
                message = self.registry.execute_call(call["id"], name, arguments)
            replies.append(message)
            result = json.loads(message["content"])
            if report:
                report.log_call(call["id"], name, result, (perf_counter() - started) * 1000)
            if trace and name == "todoWrite" and result["ok"]:
                for task in result["data"]["todos"]:
                    trace(format_task(task))
            elif trace:
                trace("成功" if result["ok"] else result["error"]["message"])
            if result["ok"]:
                if name == self.profile.final_tool:
                    answer = result["data"]["answer"]
                    if self.profile.validate_answer and not self.profile.validate_answer(answer):
                        raise ModelError("工具最终输出格式无效")
                    return {"messages": [*replies, {"role": "assistant", "content": answer}],
                            "partial_replies": [], "rejected": 0}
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
        return {"messages": replies, "rejected": rejected, "partial_replies": []}

    def run(self, question: str, trace: Callable[[str], None] | None = None, *,
            thread_id: str | None = None) -> str:
        return self.run_report(question, trace, thread_id=thread_id).answer

    def run_report(self, question: str, trace: Callable[[str], None] | None = None, *,
                   thread_id: str | None = None) -> Report:
        if thread_id is not None and not self.profile.memory:
            raise ValueError("无状态任务不接受会话编号")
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
            "messages": [{"role": "system", "content": self.profile.system_prompt},
                         *background, *history, {"role": "user", "content": question}],
            "steps": 0, "seen": set(), "rejected": 0, "reminded": False,
        }
        active = execution.get()
        if active and active.snapshot:
            state = active.restore()
        elif active:
            active.initial_count = len(state["messages"])
        initial_count = active.initial_count if active else len(state["messages"])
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
        if self.long_term:
            try:
                self.long_term.learn(question, result["messages"][initial_count:])
            except Exception as exc:
                logging.warning("长期记忆保存失败 (%s)", type(exc).__name__)
        return result["messages"][-1]["content"], report.tasks if report is not None else []

"""Conversation checkpoints contain completed dialogue, never intermediate tool calls."""
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .execution import execution
from .summary import roll_summary


class Conversation(TypedDict, total=False):
    question: str
    history: list[dict[str, str]]
    answer: str
    summary: str
    tasks: list[dict]
    completed_run: str | None


@dataclass(frozen=True)
class Request:
    trace: Callable[[str], None] | None


def recent_history(messages: list[dict], max_turns: int, max_chars: int) -> list[dict]:
    """Keep a contiguous suffix of user/assistant pairs; never split an exchange."""
    start = len(messages)
    while start >= 2 and max_turns:
        size = sum(len(m["content"]) for m in messages[start - 2:start])
        if size > max_chars:
            break
        max_chars -= size
        max_turns -= 1
        start -= 2
    return messages[start:]


class ConversationMemory:
    def __init__(self, respond: Callable, saver: BaseCheckpointSaver | None,
                 max_turns: int, max_chars: int, *, scope: str = ""):
        if max_turns < 1 or max_chars < 1:
            raise ValueError("历史轮数和字符数上限必须为正数")
        self.scope = scope
        self.saver = saver if saver is not None else InMemorySaver()
        self._locks = [Lock() for _ in range(32)]

        def exchange(state: Conversation, runtime: Runtime[Request]) -> Conversation:
            saved = state.get("history", [])
            history = recent_history(saved, max_turns, max_chars)
            summary = roll_summary(state.get("summary", ""), saved[:len(saved) - len(history)])
            question = state["question"]
            answer, tasks = respond(question, runtime.context.trace, history, summary)
            completed = history + [{"role": "user", "content": question},
                                   {"role": "assistant", "content": answer}]
            retained = recent_history(completed, max_turns, max_chars)
            evicted = completed[:len(completed) - len(retained)]
            active = execution.get()
            return {"completed_run": active.run_id if active else None, "history": retained, "answer": answer, "tasks": tasks,
                    "summary": roll_summary(summary, evicted)}

        builder = StateGraph(Conversation, context_schema=Request)
        builder.add_node("exchange", exchange)
        builder.add_edge(START, "exchange")
        builder.add_edge("exchange", END)
        self.graph = builder.compile(checkpointer=self.saver)

    def _key(self, thread_id: str) -> str:
        return f"{self.scope}:{thread_id}" if self.scope else thread_id

    def _lock(self, thread_id: str):
        if not thread_id.strip():
            raise ValueError("会话 ID 不能为空")
        return self._locks[hash(thread_id) % len(self._locks)]

    def run(self, thread_id: str, question: str, trace: Callable | None) -> str:
        config = {"configurable": {"thread_id": self._key(thread_id)}}
        with self._lock(thread_id):
            active = execution.get()
            if active and active.resume:
                # The worker can die between committing the exchange and publishing done.
                saved = self.graph.get_state(config).values
                if saved.get("completed_run") == active.run_id:
                    return saved["answer"]
            result = self.graph.invoke({"question": question}, config=config,
                                       context=Request(trace), durability="exit")
            return result["answer"]

    def history(self, thread_id: str) -> list[dict]:
        with self._lock(thread_id):
            state = self.graph.get_state({"configurable": {"thread_id": self._key(thread_id)}})
            return state.values.get("history", [])

    def tasks(self, thread_id: str) -> list[dict]:
        with self._lock(thread_id):
            state = self.graph.get_state({"configurable": {"thread_id": self._key(thread_id)}})
            return state.values.get("tasks", [])

    def summary(self, thread_id: str) -> str:
        with self._lock(thread_id):
            state = self.graph.get_state({"configurable": {"thread_id": self._key(thread_id)}})
            return state.values.get("summary", "")

    def clear(self, thread_id: str) -> None:
        with self._lock(thread_id):
            self.saver.delete_thread(self._key(thread_id))

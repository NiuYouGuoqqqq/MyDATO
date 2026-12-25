"""Bridge the API worker to an independent, run-scoped LangGraph thread."""
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable

from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt


class RunInterrupted(Exception):
    """Notify the outer conversation graph that no answer is ready to commit."""


@dataclass
class Execution:
    check: Callable[[], bool]
    graph: CompiledStateGraph
    run_id: str
    resume: bool = False
    interrupted: bool = False

    @property
    def config(self):
        return {"configurable": {"thread_id": self.run_id}}

    def boundary(self, node):
        # Replay the same interrupt on re-entry to consume Command(resume=True).
        if self.interrupted:
            interrupt(node)
            self.interrupted = False
        if self.check():
            interrupt(node)


execution: ContextVar[Execution | None] = ContextVar("execution", default=None)

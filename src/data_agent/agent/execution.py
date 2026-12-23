"""Cooperative pause at graph boundaries. JSON only, no executable serialization."""
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable

from data_agent.reporting.evidence import current_report
from .planner import Task


class Paused(Exception):
    def __init__(self, payload):
        super().__init__("Paused")
        self.payload = payload


@dataclass
class Execution:
    check: Callable[[], bool]
    snapshot: dict | None
    initial_count: int = 0

    def restore(self):
        state = self.snapshot["state"]
        return {**state, "seen": set(state["seen"]),
                "tasks": [Task.model_validate(t) for t in state["tasks"]]}


execution: ContextVar[Execution | None] = ContextVar("execution", default=None)


def boundary(node, state):
    control = execution.get()
    if control and control.check():
        report = current_report.get()
        raise Paused(dict(node=node, initial_count=control.initial_count, state={**state, "seen": sorted(state["seen"]),
                                           "tasks": [t.model_dump() for t in state["tasks"]]},
                          report={**report.model_dump(mode="json"), "failed_sql": sorted(report.failed_sql)}))

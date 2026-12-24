"""Cooperative pause at graph boundaries. JSON only, no executable serialization."""
import json
from copy import deepcopy
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable

from data_agent.reporting.evidence import current_report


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
        self.initial_count = self.snapshot["initial_count"]
        state = deepcopy(self.snapshot["state"])
        state["seen"] = set(state["seen"])
        # Older snapshots stored planner tasks separately and tagged SQL calls.
        legacy = state.pop("tasks", [])
        report = current_report.get()
        if legacy and report is not None:
            refs = {e["call_id"]: e["evidence_id"] for e in report.trace if e.get("evidence_id")}
            for task in legacy:
                ref = refs.get(task.pop("call_id", None))
                task["evidence_ids"] = [ref] if ref else []
                if task["status"] == "running":
                    task["status"] = "in_progress"
            report.tasks = legacy
            state["messages"].insert(1, {"role": "user", "content":
                "恢复本轮任务，请用 todoWrite 更新清单。" + json.dumps(legacy, ensure_ascii=False)})
            self.initial_count += 1
            if self.snapshot["node"] == "tools":
                for call in state["messages"][-1]["tool_calls"]:
                    fn = call["function"]
                    if fn["name"] == "query_sql":
                        try:
                            args = json.loads(fn["arguments"])
                        except ValueError:
                            continue
                        if isinstance(args, dict):
                            args.pop("task_id", None)
                            fn["arguments"] = json.dumps(args, ensure_ascii=False)
        return state


execution: ContextVar[Execution | None] = ContextVar("execution", default=None)


def boundary(node, state):
    control = execution.get()
    if control and control.check():
        report = current_report.get()
        raise Paused(dict(node=node, initial_count=control.initial_count,
                          state={**state, "seen": sorted(state["seen"])},
                          report={**report.model_dump(mode="json"), "probes": sorted(report.probes),
                                  "failed_sql": sorted(report.failed_sql)}))

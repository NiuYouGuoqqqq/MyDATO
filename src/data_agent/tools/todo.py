"""A complete, per-question checklist stored alongside the report evidence."""
from typing import Literal

from pydantic import Field

from data_agent.reporting.evidence import current_report
from .base import Tool, ToolArgs, ToolError


class Todo(ToolArgs):
    id: int | None = Field(default=None, description="可省略，填写时须等于从 1 开始的位置")
    description: str = Field(min_length=1, max_length=200)
    status: Literal["pending", "in_progress", "completed", "failed"]
    depends_on: list[int] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list, description="完成时引用本轮证据，例如 E1")
    error: str | None = Field(default=None, max_length=300)


class TodoWrite(ToolArgs):
    todos: list[Todo] = Field(min_length=1, max_length=16)


def write_todos(todos):
    report = current_report.get()
    if report is None:
        raise ToolError("no_session", "请在 Agent 问答中更新任务清单")
    tasks = []
    for i, item in enumerate(todos, 1):
        if item.get("id") not in (None, i):
            raise ToolError("invalid_todo", "任务编号应与从 1 开始的位置一致")
        tasks.append({**item, "id": i})
    if len({t["description"] for t in tasks}) != len(tasks):
        raise ToolError("invalid_todo", "任务描述不能重复")
    if sum(t["status"] == "in_progress" for t in tasks) > 1:
        raise ToolError("invalid_todo", "最多一项任务执行中")
    for previous in report.tasks:
        if previous["status"] == "completed":
            i = previous["id"] - 1
            if (i >= len(tasks) or tasks[i]["description"] != previous["description"]
                    or tasks[i]["status"] != "completed"):
                raise ToolError("invalid_todo", "请保留已完成任务的编号、描述与完成状态")
    for task in tasks:
        deps = task["depends_on"]
        if any(i < 1 or i >= task["id"] for i in deps):
            raise ToolError("invalid_todo", "依赖只能引用前序任务编号")
        if task["status"] in ("in_progress", "completed") and any(
                tasks[i-1]["status"] != "completed" for i in deps):
            raise ToolError("invalid_todo", "请先完成依赖任务")
        refs = task["evidence_ids"]
        if any(key not in report.evidence for key in refs):
            raise ToolError("invalid_todo", "引用了本轮不存在的证据")
        if task["status"] == "completed" and not refs:
            raise ToolError("invalid_todo", "完成任务时请填写 evidence_ids")
        if task["status"] == "failed" and not task["error"]:
            raise ToolError("invalid_todo", "请填写失败原因 error")
    report.tasks = tasks
    return {"todos": tasks}


def format_task(task):
    labels = {"pending": "待处理", "running": "执行中", "in_progress": "执行中",
              "completed": "已完成", "failed": "失败"}
    error = f"（{task['error']}）" if task.get("error") else ""
    return f"[{task['id']} {labels[task['status']]}] {task['description']}{error}"


TODO_WRITE = Tool("todoWrite", "创建或更新本轮任务清单，提交完整 todos，完成项需引用证据。",
                  TodoWrite, write_todos)

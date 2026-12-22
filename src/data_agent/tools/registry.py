import json
import logging

from pydantic import ValidationError

from data_agent.reporting.evidence import current_report
from .base import Tool, ToolError

logger = logging.getLogger(__name__)


def failure(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"工具已注册: {tool.name}")
        self._tools[tool.name] = tool

    def schemas(self) -> list[dict]:
        """OpenAI Chat Completions tools parameter."""
        return [tool.schema() for tool in self._tools.values()]

    def execute(self, name: str, arguments: dict | str) -> dict:
        tool = self._tools.get(name)
        if tool is None:
            return failure("unknown_tool", "未知工具，请使用已注册的工具")
        try:
            if isinstance(arguments, str):
                args = tool.arguments.model_validate_json(arguments)
            else:
                args = tool.arguments.model_validate(arguments)
        except ValidationError as exc:
            issue = exc.errors(include_input=False)[0]
            field = ".".join(map(str, issue["loc"])) or "arguments"
            return failure("invalid_arguments", f"{field}: {issue['msg']}")

        try:
            arguments = args.model_dump()
            data = tool.handler(**arguments)
            report = current_report.get()
            if report and name in ("query_sql", "calculate", "contribution", "time_range", "charts"):
                key = report.record(name, data, arguments)
                data = {**data, "evidence_id": key}
            return {"ok": True, "data": data}
        except ToolError as exc:
            return failure(exc.code, str(exc))
        except Exception as exc:
            # Avoid including connection details, raw SQL or credentials in tool messages.
            logger.error("Tool %s failed (%s)", name, type(exc).__name__)
            return failure("execution_failed", "工具执行失败，请检查服务配置及运行状态")

    def execute_call(self, call_id: str, name: str, arguments: str) -> dict:
        """Build the tool message for a model's function call."""
        result = self.execute(name, arguments)
        return {"role": "tool", "tool_call_id": call_id,
                "content": json.dumps(result, ensure_ascii=False)}

"""One evidence ledger per request. The context is never shared across turns."""
import json
import re
from contextvars import ContextVar
from decimal import Decimal

from pydantic import BaseModel, Field


class Report(BaseModel):
    question: str
    probes: set[str] = Field(default_factory=set, exclude=True)
    failed_sql: set[str] = Field(default_factory=set, exclude=True)
    answer: str = ""
    evidence: dict[str, dict] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    trace: list[dict] = Field(default_factory=list)
    steps: int = 0
    tool_calls: int = 0
    elapsed_ms: float = 0
    tasks: list[dict] = Field(default_factory=list)

    def record(self, name: str, data: dict, arguments: dict) -> str:
        key = f"E{len(self.evidence)+1}"
        self.evidence[key] = {"tool": name, "arguments": arguments, "data": data}
        if data.get("truncated"):
            self.warnings.append(f"{key} 仅展示前 {data['row_count']} 行")
        if name == "query_sql":
            if not data["rows"]:
                self.warnings.append(f"{key} 没有匹配记录")
            elif any(v is None for row in data["rows"] for v in row.values()):
                self.warnings.append(f"{key} 含 NULL，不能直接按零处理")
        return key

    def log_call(self, call_id, name, result, elapsed_ms):
        self.trace.append({
            "call_id": call_id, "tool": name, "ok": result["ok"],
            "elapsed_ms": round(elapsed_ms, 3),
            "error_code": result.get("error", {}).get("code"),
            "evidence_id": result.get("data", {}).get("evidence_id"),
        })

    def check_answer(self):
        for key in sorted(set(re.findall(r"E\d+", self.answer))):
            if key not in self.evidence:
                self.warnings.append(f"无对应证据 {key}")
        if not self.evidence:
            return
        # Flag unmatched numeric claims for review. Dates, SQL and IDs are not metrics.
        text = re.sub(r"```.*?```|`[^`]*`|\bE\d+\b|\d{4}-\d\d-\d\d", "", self.answer, flags=re.S)
        numbers = set()
        def visit(value):
            if isinstance(value, dict):
                for v in value.values():
                    visit(v)
            elif isinstance(value, list):
                for v in value:
                    visit(v)
            elif re.fullmatch(r"-?\d+(?:\.\d+)?", str(value)):
                numbers.add(Decimal(str(value)))
        for entry in self.evidence.values():
            data = entry["data"]
            visit(data.get("rows", data))
        for number in set(re.findall(r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?![\d年月日季度])", text.replace(",", ""), re.ASCII)):
            if Decimal(number) not in numbers:
                self.warnings.append(f"请复核数值 {number}，未在本轮结果中直接匹配")

    def markdown(self) -> str:
        lines = [self.answer]
        if self.warnings:
            lines.extend(["", "### 校验提示", *["- " + w for w in self.warnings]])
        if self.evidence:
            lines.extend(["", "### 执行证据"])
        for key, item in self.evidence.items():
            data = item["data"]
            if item["tool"] == "query_sql":
                lines.extend([f"**{key}** · 返回 {data['row_count']} 行",
                              "~~~~sql", data.get("executed_sql") or item["arguments"]["sql"], "~~~~"])
            else:
                lines.extend([f"**{key}** · {item['tool']}", "~~~~json",
                              json.dumps(data, ensure_ascii=False), "~~~~"])
        lines.extend(["", f"模型 {self.steps} 轮 · 工具 {self.tool_calls} 次 · 耗时 {self.elapsed_ms:.0f} ms"])
        return "\n".join(lines)


current_report: ContextVar[Report | None] = ContextVar("current_report", default=None)

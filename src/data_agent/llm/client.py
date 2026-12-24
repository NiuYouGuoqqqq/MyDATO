"""Chat Completions adapter. Only retain fields needed for the next request."""
from openai import OpenAI, OpenAIError
from pydantic import BaseModel, Field, ValidationError
from typing import Literal


class ModelError(RuntimeError):
    pass


class Function(BaseModel):
    name: str = Field(min_length=1)
    arguments: str


class ToolCall(BaseModel):
    id: str = Field(min_length=1)
    type: Literal["function"] = "function"
    function: Function


class Turn(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)


class ChatClient:
    def __init__(self, client: OpenAI, model: str):
        self.client = client
        self.model = model

    def chat(self, messages: list[dict], tools: list[dict]) -> Turn:
        try:
            response = self.client.chat.completions.create(
                model=self.model, messages=messages,
                **({"tools": tools, "tool_choice": "auto"} if tools else {})
            )
        except OpenAIError as exc:
            raise ModelError(f"模型请求失败（{type(exc).__name__}），请检查配置或网络") from exc
        if not response.choices:
            raise ModelError("模型没有返回候选消息")
        choice = response.choices[0]
        if choice.finish_reason not in {"stop", "tool_calls"}:
            raise ModelError(f"模型未正常完成回答（{choice.finish_reason}）")
        message = choice.message
        try:
            turn = Turn(content=message.content or getattr(message, "refusal", None),
                        tool_calls=[call.model_dump() for call in message.tool_calls or []])
        except ValidationError as exc:
            raise ModelError("模型工具调用格式无效") from exc
        if choice.finish_reason == "tool_calls" and not turn.tool_calls:
            raise ModelError("模型未提供工具调用信息")
        return turn

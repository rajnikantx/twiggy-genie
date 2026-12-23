"""The language model behind Genie, behind one small interface.

Genie's loop only needs: given the conversation and the tools, return some text
and/or tool calls. Keeping that behind `ChatModel` means the OpenAI client is
one replaceable piece, and tests can script a model exactly.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ModelReply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ChatModel(Protocol):
    name: str

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply:
        """One model turn. `messages` and `tools` use the OpenAI chat format."""
        ...


#: The reason given when no OpenAI key is set at all (as opposed to a failed call).
NOT_CONFIGURED = "not configured"


class ModelUnavailable(Exception):
    """The model could not be reached or is not configured."""


class OpenAIChatModel:
    def __init__(self, api_key: str, model: str, *, timeout: float = 40.0) -> None:
        from openai import AsyncOpenAI  # imported here so the app starts without a key

        self.name = model
        self._client = AsyncOpenAI(api_key=api_key, timeout=timeout, max_retries=2)

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply:
        from openai import OpenAIError

        try:
            response = await self._client.chat.completions.create(
                model=self.name, messages=messages, tools=tools or None,
                parallel_tool_calls=False)
        except OpenAIError as error:
            raise ModelUnavailable(type(error).__name__) from error
        message = response.choices[0].message
        calls: list[ToolCall] = []
        for call in message.tool_calls or []:
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except ValueError:
                arguments = {}
            calls.append(ToolCall(call.id, call.function.name,
                                  arguments if isinstance(arguments, dict) else {}))
        usage = response.usage
        return ModelReply(
            text=message.content or "", tool_calls=calls,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0)

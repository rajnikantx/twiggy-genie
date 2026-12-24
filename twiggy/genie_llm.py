"""The language model behind Genie, behind one small interface.

Genie's loop only needs: given the conversation and the tools, return some text
and/or tool calls. Keeping that behind `ChatModel` means the OpenAI client is
one replaceable piece, and tests can script a model exactly.
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol


TokenCallback = Callable[[str], Awaitable[None]]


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


def _parse_args(raw: str) -> dict[str, Any]:
    try:
        arguments = json.loads(raw or "{}")
    except ValueError:
        return {}
    return arguments if isinstance(arguments, dict) else {}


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
        calls = [ToolCall(call.id, call.function.name, _parse_args(call.function.arguments or ""))
                 for call in (message.tool_calls or [])]
        usage = response.usage
        return ModelReply(
            text=message.content or "", tool_calls=calls,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0)

    async def stream_complete(self, messages: list[dict], tools: list[dict],
                              on_token: TokenCallback) -> ModelReply:
        """Stream text tokens via `on_token` while collecting any tool calls and usage."""
        from openai import OpenAIError

        text_parts: list[str] = []
        raw_calls: dict[int, dict[str, str]] = {}
        prompt_tokens = completion_tokens = 0
        try:
            stream = await self._client.chat.completions.create(
                model=self.name, messages=messages, tools=tools or None,
                parallel_tool_calls=False, stream=True,
                stream_options={"include_usage": True})
            async for chunk in stream:
                if chunk.usage:
                    prompt_tokens = chunk.usage.prompt_tokens or 0
                    completion_tokens = chunk.usage.completion_tokens or 0
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    text_parts.append(delta.content)
                    await on_token(delta.content)
                for call in delta.tool_calls or []:
                    slot = raw_calls.setdefault(call.index, {"id": "", "name": "", "args": ""})
                    if call.id:
                        slot["id"] = call.id
                    if call.function:
                        if call.function.name:
                            slot["name"] += call.function.name
                        if call.function.arguments:
                            slot["args"] += call.function.arguments
        except OpenAIError as error:
            raise ModelUnavailable(type(error).__name__) from error
        calls = [ToolCall(slot["id"], slot["name"], _parse_args(slot["args"]))
                 for _, slot in sorted(raw_calls.items())]
        return ModelReply(text="".join(text_parts), tool_calls=calls,
                          prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)

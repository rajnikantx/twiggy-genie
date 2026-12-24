"""POST /api/chat: one Genie turn, as JSON or as a stream of events.

Genie reaches the tools the same way any outside agent does: through /mcp,
with the caller's own token. It has no private path into the commerce core, so
every guardrail that protects outside agents protects Genie too.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from psycopg.types.json import Jsonb
from starlette.concurrency import run_in_threadpool

from .config import DEFAULT_OPENAI_MODEL
from .errors import ApiError
from .genie import HISTORY_MESSAGES, TurnResult, run_turn
from .genie_llm import NOT_CONFIGURED, ChatModel, ModelReply, ModelUnavailable, OpenAIChatModel
from .mcp_server import MCP_PATH
from .web import Caller, current_user, json_object, request_token

router = APIRouter()

MAX_MESSAGE_CHARS = 1000
MAX_AUDIO_BYTES = 5 * 1024 * 1024
_INTERNAL = "http://genie.internal"
_AUDIO_EXTS = {
    "audio/webm": "webm", "video/webm": "webm",
    "audio/ogg": "ogg", "audio/opus": "ogg",
    "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/m4a": "m4a",
    "audio/wav": "wav", "audio/x-wav": "wav",
    "audio/mpeg": "mp3", "audio/mp3": "mp3",
}
_VOICE_PROMPT = (
    "Live voice dictation for a food delivery app in English, Hinglish, or Hindi. "
    "Output clean, accurate, properly punctuated text in the speaker's language "
    "(English, Romanized Hinglish, or Devanagari Hindi) without filler sounds. "
    "Common terms: biryani, paneer, dosa, idli, masala, spicy, teekha, meetha, veg, non-veg, "
    "jain, rupees, ₹, ke andar, bina moongfali, peanut, dairy, gluten, haan, nahi, order kar do."
)


class _NoModel:
    """Used when no OpenAI key is configured."""
    name = "none"

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply:
        raise ModelUnavailable(NOT_CONFIGURED)


def _dish_words(state: Any) -> frozenset[str]:
    """Words from the menu's dish and cuisine names, collected once."""
    if getattr(state, "genie_dish_words", None) is None:
        words: set[str] = set()
        for dish in state.catalogue.dishes.values():
            words.update(re.findall(r"[a-z]{3,}", dish["base_name"].lower()))
        for restaurant in state.catalogue.restaurants.values():
            words.update(re.findall(r"[a-z]{3,}", restaurant["cuisine"].lower()))
        state.genie_dish_words = frozenset(words - {"and", "with", "the"})
    return state.genie_dish_words


def _model(state: Any) -> ChatModel:
    if getattr(state, "genie_model", None) is None:
        settings = state.settings
        # The key is the only thing that must be supplied; the model name has a default.
        state.genie_model = (
            OpenAIChatModel(settings.openai_api_key, settings.openai_model or DEFAULT_OPENAI_MODEL)
            if settings.openai_api_key else _NoModel())
    return state.genie_model


class McpTools:
    """The MCP tools, in the shape Genie's loop expects."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self._schemas: dict[str, dict] | None = None

    async def schemas(self, names: tuple[str, ...]) -> list[dict]:
        if self._schemas is None:
            tools = (await self._client.list_tools()).tools
            self._schemas = {tool.name: {"type": "function", "function": {
                "name": tool.name, "description": tool.description or "",
                "parameters": tool.input_schema}} for tool in tools}
        return [self._schemas[name] for name in names if name in self._schemas]

    async def call(self, name: str, arguments: dict) -> tuple[bool, dict]:
        result = await self._client.call_tool(name, arguments)
        if result.is_error:
            text = result.content[0].text if result.content else ""
            try:
                return False, json.loads(text)["error"]
            except (ValueError, KeyError, TypeError):
                return False, {"code": "INVALID_ARGUMENTS", "message": text[:300]}
        return True, result.structured_content or {}


@asynccontextmanager
async def open_tools(app: Any, token: str) -> AsyncIterator[McpTools]:
    """An MCP client connected to this app's own /mcp, as the given user."""
    async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=_INTERNAL, timeout=30,
            headers={"Authorization": f"Bearer {token}"}) as http:
        async with Client(streamable_http_client(_INTERNAL + MCP_PATH, http_client=http)) as client:
            yield McpTools(client)


# --- conversations -----------------------------------------------------------

def _load(db: Any, user_id: int, conversation_id: Any) -> tuple[str, dict, list[dict]]:
    with db.connection() as conn:
        if conversation_id is None:
            new_id = "cnv_" + secrets.token_hex(8)
            conn.execute("insert into conversations (id, user_id) values (%s, %s)",
                         (new_id, user_id))
            return new_id, {}, []
        row = None
        if isinstance(conversation_id, str) and len(conversation_id) <= 100:
            row = conn.execute("select id, state from conversations where id = %s and user_id = %s",
                               (conversation_id, user_id)).fetchone()
        if row is None:  # someone else's conversation looks exactly like a missing one
            raise ApiError(404, "NOT_FOUND", "No such conversation for this user.")
        history = conn.execute(
            "select role, content from (select id, role, content from messages "
            "where conversation_id = %s order by id desc limit %s) recent order by id",
            (row["id"], HISTORY_MESSAGES)).fetchall()
        return row["id"], row["state"], [dict(message) for message in history]


TITLE_CHARS = 60
MAX_LISTED_CHATS = 50


def _title(text: str) -> str:
    """A one-line name for a chat, from the user's first message."""
    line = " ".join(text.split())
    return line if len(line) <= TITLE_CHARS else line[:TITLE_CHARS - 1].rstrip() + "…"


def _save(db: Any, conversation_id: str, text: str, result: TurnResult) -> None:
    with db.connection() as conn:
        # The first message names the chat in the history list.
        conn.execute("update conversations set state = %s, updated_at = now(), "
                     "title = case when title = '' then %s else title end where id = %s",
                     (Jsonb(result.state), _title(text), conversation_id))
        conn.execute("insert into messages (conversation_id, role, content) values (%s, 'user', %s)",
                     (conversation_id, text))
        conn.execute("insert into messages (conversation_id, role, content, trace) "
                     "values (%s, 'assistant', %s, %s)",
                     (conversation_id, result.reply, Jsonb(result.trace)))


def _body(conversation_id: str, result: TurnResult, model_name: str) -> dict:
    return {
        "conversation_id": conversation_id, "reply": result.reply, "kind": result.kind,
        "trace": result.trace, "preview": result.preview, "order": result.order,
        "awaiting_confirmation": "pending" in result.state,
        "usage": {"model": model_name, "model_calls": result.model_calls,
                  "prompt_tokens": result.prompt_tokens,
                  "completion_tokens": result.completion_tokens},
    }


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# --- routes ------------------------------------------------------------------

@router.post("/api/chat")
async def chat(request: Request, caller: Caller = Depends(current_user),
               body: dict = Depends(json_object)) -> Any:
    """Body: {"message": "...", "conversation_id": "..."?, "stream": false}.

    With "stream": true (or Accept: text/event-stream) the reply is a stream of
    events: tool_call, tool_result, then message (the full result) and done.
    """
    state = request.app.state
    state.limiter.check(f"chat:{caller.id}", limit=30, window_seconds=60)
    text = body.get("message")
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "INVALID_REQUEST", "Send a non-empty \"message\".", field="message")
    text = text.strip()
    if len(text) > MAX_MESSAGE_CHARS:
        raise ApiError(400, "INVALID_REQUEST",
                       f"A message can be at most {MAX_MESSAGE_CHARS} characters.", field="message")
    token = request_token(request)
    model = _model(state)
    conversation_id, saved_state, history = await run_in_threadpool(
        _load, state.db, caller.id, body.get("conversation_id"))

    async def run(emit: Any = None) -> dict:
        async with open_tools(request.app, token) as tools:
            result = await run_turn(model, tools, saved_state, history, text, emit,
                                    dish_words=_dish_words(state))
        await run_in_threadpool(_save, state.db, conversation_id, text, result)
        return _body(conversation_id, result, model.name)

    wants_stream = body.get("stream") is True or "text/event-stream" in request.headers.get("accept", "")
    if not wants_stream:
        return await run()

    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event: dict) -> None:
        await queue.put((event["type"], event))

    async def worker() -> None:
        try:
            await queue.put(("message", await run(emit)))
        except Exception:  # details stay in the server log
            await queue.put(("error", {"code": "INTERNAL_ERROR",
                                       "message": "Something went wrong on our side."}))
        await queue.put(("done", {}))

    async def events() -> AsyncIterator[str]:
        task = asyncio.create_task(worker())
        try:
            while True:
                name, data = await queue.get()
                yield _sse(name, data)
                if name == "done":
                    break
        finally:
            task.cancel()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no"})


@router.get("/api/chats")
def list_conversations(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """The caller's own past chats, most recent first. Empty chats are not listed."""
    with request.app.state.db.connection() as conn:
        rows = conn.execute(
            "select id, title, updated_at from conversations "
            "where user_id = %s and title <> '' order by updated_at desc, id desc limit %s",
            (caller.id, MAX_LISTED_CHATS)).fetchall()
    return {"chats": [{"conversation_id": row["id"], "title": row["title"],
                       "updated_at": row["updated_at"].isoformat()} for row in rows]}


@router.get("/api/chat/{conversation_id}")
def read_conversation(conversation_id: str, request: Request,
                      caller: Caller = Depends(current_user)) -> dict:
    """The messages of one of the caller's conversations, oldest first."""
    with request.app.state.db.connection() as conn:
        owner = conn.execute(
            "select id, title, state from conversations where id = %s and user_id = %s",
            (conversation_id[:100], caller.id)).fetchone()
        if owner is None:
            raise ApiError(404, "NOT_FOUND", "No such conversation for this user.")
        rows = conn.execute("select role, content, trace, at from messages "
                            "where conversation_id = %s order by id", (owner["id"],)).fetchall()
    return {"conversation_id": owner["id"], "title": owner["title"],
            "awaiting_confirmation": "pending" in owner["state"],
            "messages": [
                {"role": row["role"], "content": row["content"], "trace": row["trace"],
                 "at": row["at"].isoformat()} for row in rows]}


@router.delete("/api/chat/{conversation_id}")
def delete_conversation(conversation_id: str, request: Request,
                        caller: Caller = Depends(current_user)) -> dict:
    """Remove one of the caller's chats from their history. Orders are not touched."""
    with request.app.state.db.connection() as conn:
        gone = conn.execute(
            "delete from conversations where id = %s and user_id = %s returning id",
            (conversation_id[:100], caller.id)).fetchone()
    if gone is None:   # someone else's chat looks exactly like a missing one
        raise ApiError(404, "NOT_FOUND", "No such conversation for this user.")
    return {"deleted": True, "conversation_id": gone["id"]}


async def _transcribe_openai(api_key: str, audio: bytes, filename: str, content_type: str) -> str:
    """Transcribe English, Hinglish, or Hindi voice audio using the configured OpenAI key."""
    from openai import AsyncOpenAI, OpenAIError

    client = AsyncOpenAI(api_key=api_key, timeout=30.0, max_retries=1)
    last_error: Exception | None = None
    for model_name in ("gpt-4o-mini-transcribe", "whisper-1"):
        try:
            result = await client.audio.transcriptions.create(
                model=model_name,
                file=(filename, audio, content_type),
                prompt=_VOICE_PROMPT,
            )
            return (getattr(result, "text", None) or "").strip()
        except OpenAIError as error:
            last_error = error
            if getattr(error, "status_code", None) in (400, 404):
                continue   # fall back to whisper-1 if gpt-4o-mini-transcribe is unavailable
            raise ApiError(502, "VOICE_TRANSCRIBE_FAILED",
                           "Could not transcribe audio right now. Please try again or type.") from error
    raise ApiError(502, "VOICE_TRANSCRIBE_FAILED",
                   "Could not transcribe audio right now. Please try again or type.") from last_error


@router.post("/api/voice/transcribe")
async def transcribe_voice(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """Accept raw microphone audio (webm/ogg/mp4/wav/mp3) and return transcribed text.

    Reuses the app's existing OPENAI_API_KEY — no extra voice API key is needed.
    Supports English, Hindi, and Hinglish seamlessly across every browser.
    """
    state = request.app.state
    state.limiter.check(f"voice:{caller.id}", limit=60, window_seconds=60)
    transcriber = getattr(state, "voice_transcriber", None)
    api_key = state.settings.openai_api_key
    if transcriber is None and not api_key:
        raise ApiError(503, "VOICE_NOT_CONFIGURED",
                       "Server voice transcription requires OPENAI_API_KEY.")

    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_AUDIO_BYTES:
        raise ApiError(413, "AUDIO_TOO_LARGE", "Voice recording is too long (max 5 MB).")

    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_AUDIO_BYTES:
            raise ApiError(413, "AUDIO_TOO_LARGE", "Voice recording is too long (max 5 MB).")
        chunks.append(chunk)
    audio = b"".join(chunks)
    if len(audio) < 100:
        raise ApiError(400, "AUDIO_TOO_SHORT", "No audio was recorded. Tap the mic and speak clearly.")

    raw_ct = (request.headers.get("content-type") or "audio/webm").split(";")[0].strip().lower()
    ext = _AUDIO_EXTS.get(raw_ct, "webm")
    content_type = raw_ct if raw_ct in _AUDIO_EXTS else "audio/webm"
    filename = f"voice.{ext}"

    if transcriber is not None:
        text = (await transcriber(audio, filename, content_type) or "").strip()
    else:
        text = await _transcribe_openai(api_key, audio, filename, content_type)
    return {"text": text[:MAX_MESSAGE_CHARS]}

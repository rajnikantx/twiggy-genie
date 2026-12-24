"""Voice endpoints: OpenAI Realtime WebRTC transcription + batch fallback.

- POST /api/voice/realtime: exchanges a browser WebRTC SDP offer with OpenAI's
  Realtime Transcription API (`gpt-live-transcribe`, fallback `gpt-4o-mini-transcribe`)
  using a server-minted ephemeral secret. Audio then streams directly from browser
  to OpenAI over WebRTC for sub-second word-by-word transcription and self-correction
  without relaxing CSP (`connect-src 'self'`) or exposing any API key.
- POST /api/voice/transcribe: batch audio upload fallback for environments where
  WebRTC is unavailable.
"""
from __future__ import annotations

import httpx2
from fastapi import APIRouter, Depends, Request, Response

from twiggy.api.deps import Caller, current_user
from twiggy.core.errors import ApiError

router = APIRouter()

MAX_AUDIO_BYTES = 5 * 1024 * 1024
MAX_SDP_BYTES = 64 * 1024
MAX_TRANSCRIPT_CHARS = 1000
_REALTIME_CALLS_URL = "https://api.openai.com/v1/realtime/calls"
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
_VOICE_KEYWORDS = [
    "biryani", "paneer", "dosa", "idli", "masala", "spicy", "teekha", "meetha",
    "jain", "veg", "non-veg", "rupees", "moongfali", "peanut", "dairy", "gluten",
    "dabeli", "pav bhaji", "gulab jamun", "rasmalai", "lassi", "haan", "nahi",
]


def _realtime_sessions() -> list[dict]:
    """Preferred Realtime transcription session configs, in fallback order."""
    return [
        {
            "type": "transcription",
            "audio": {
                "input": {
                    "noise_reduction": {"type": "near_field"},
                    "transcription": {
                        "model": "gpt-live-transcribe",
                        "languages": ["en", "hi"],
                        "prompt": _VOICE_PROMPT,
                        "keywords": _VOICE_KEYWORDS,
                    },
                    "turn_detection": None,
                }
            },
        },
        {
            "type": "transcription",
            "audio": {
                "input": {
                    "noise_reduction": {"type": "near_field"},
                    "transcription": {
                        "model": "gpt-4o-mini-transcribe",
                        "prompt": _VOICE_PROMPT,
                    },
                    "turn_detection": {"type": "server_vad", "silence_duration_ms": 450},
                }
            },
        },
    ]


async def _start_realtime_call(api_key: str, sdp_offer: str) -> str:
    """Mint a 60s ephemeral transcription secret and exchange the WebRTC SDP with OpenAI."""
    from openai import AsyncOpenAI, OpenAIError

    client = AsyncOpenAI(api_key=api_key, timeout=20.0, max_retries=1)
    secret_value = ""
    last_error: Exception | None = None
    for session_cfg in _realtime_sessions():
        try:
            secret = await client.realtime.client_secrets.create(
                expires_after={"anchor": "created_at", "seconds": 60},
                session=session_cfg,
            )
            secret_value = secret.value
            break
        except OpenAIError as error:
            last_error = error
            if getattr(error, "status_code", None) in (400, 404):
                continue
            raise ApiError(502, "VOICE_REALTIME_FAILED",
                           "Could not start live voice session right now.") from error
    if not secret_value:
        raise ApiError(502, "VOICE_REALTIME_FAILED",
                       "Could not start live voice session right now.") from last_error

    try:
        async with httpx2.AsyncClient(timeout=20.0) as http:
            resp = await http.post(
                _REALTIME_CALLS_URL,
                headers={"Authorization": f"Bearer {secret_value}", "Content-Type": "application/sdp"},
                content=sdp_offer.encode("utf-8"),
            )
    except Exception as error:
        raise ApiError(502, "VOICE_REALTIME_FAILED",
                       "Could not connect live voice to OpenAI.") from error

    if resp.status_code >= 400 or not resp.text.strip():
        raise ApiError(502, "VOICE_REALTIME_FAILED",
                       "OpenAI rejected the live voice connection.")
    return resp.text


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


async def _read_bounded(request: Request, *, max_bytes: int, too_large_code: str,
                        too_large_msg: str) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise ApiError(413, too_large_code, too_large_msg)
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise ApiError(413, too_large_code, too_large_msg)
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/api/voice/realtime")
async def realtime_voice_sdp(request: Request, caller: Caller = Depends(current_user)) -> Response:
    """Exchange a browser WebRTC SDP offer for an OpenAI Realtime transcription SDP answer."""
    state = request.app.state
    state.limiter.check(f"voice-rt:{caller.id}", limit=30, window_seconds=60)
    handler = getattr(state, "voice_realtime", None)
    api_key = state.settings.openai_api_key
    if handler is None and not api_key:
        raise ApiError(503, "VOICE_NOT_CONFIGURED",
                       "Live voice transcription requires OPENAI_API_KEY.")

    raw = await _read_bounded(
        request, max_bytes=MAX_SDP_BYTES,
        too_large_code="SDP_TOO_LARGE", too_large_msg="SDP offer is too large.")
    try:
        sdp_offer = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ApiError(400, "INVALID_SDP", "SDP offer must be UTF-8 text.") from None
    if not sdp_offer.startswith("v="):
        raise ApiError(400, "INVALID_SDP", "Send a valid WebRTC SDP offer.")

    if handler is not None:
        answer_sdp = await handler(sdp_offer)
    else:
        answer_sdp = await _start_realtime_call(api_key, sdp_offer)
    return Response(content=answer_sdp, media_type="application/sdp")


@router.post("/api/voice/transcribe")
async def transcribe_voice(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """Accept raw microphone audio (webm/ogg/mp4/wav/mp3) and return transcribed text."""
    state = request.app.state
    state.limiter.check(f"voice:{caller.id}", limit=60, window_seconds=60)
    transcriber = getattr(state, "voice_transcriber", None)
    api_key = state.settings.openai_api_key
    if transcriber is None and not api_key:
        raise ApiError(503, "VOICE_NOT_CONFIGURED",
                       "Server voice transcription requires OPENAI_API_KEY.")

    audio = await _read_bounded(
        request, max_bytes=MAX_AUDIO_BYTES,
        too_large_code="AUDIO_TOO_LARGE", too_large_msg="Voice recording is too long (max 5 MB).")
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
    return {"text": text[:MAX_TRANSCRIPT_CHARS]}

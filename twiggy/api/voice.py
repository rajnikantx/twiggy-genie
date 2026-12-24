"""POST /api/voice/transcribe: server-side speech-to-text for English, Hindi & Hinglish.

Reuses the app's existing OPENAI_API_KEY so voice dictation works across every
browser (Chrome, Edge, Brave, Firefox, Safari) without an extra API key.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from twiggy.core.errors import ApiError
from twiggy.api.deps import Caller, current_user

router = APIRouter()

MAX_AUDIO_BYTES = 5 * 1024 * 1024
MAX_TRANSCRIPT_CHARS = 1000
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


async def _read_audio(request: Request) -> bytes:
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
    return audio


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

    audio = await _read_audio(request)
    raw_ct = (request.headers.get("content-type") or "audio/webm").split(";")[0].strip().lower()
    ext = _AUDIO_EXTS.get(raw_ct, "webm")
    content_type = raw_ct if raw_ct in _AUDIO_EXTS else "audio/webm"
    filename = f"voice.{ext}"

    if transcriber is not None:
        text = (await transcriber(audio, filename, content_type) or "").strip()
    else:
        text = await _transcribe_openai(api_key, audio, filename, content_type)
    return {"text": text[:MAX_TRANSCRIPT_CHARS]}

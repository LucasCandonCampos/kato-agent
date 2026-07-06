import asyncio
from groq import Groq
import config

_client: Groq | None = None

def _get_client() -> Groq:
    global _client
    if _client is None:
        _client = Groq(api_key=config.GROQ_API_KEY)
    return _client


_MIME = {
    "ogg": "audio/ogg",
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "webm": "audio/webm",
}

async def transcribe(audio_bytes: bytes, filename: str = "audio.ogg", language: str = "es") -> str:
    """Transcribe audio bytes using Groq Whisper. Returns transcript text."""
    ext = filename.rsplit(".", 1)[-1].lower()
    mime = _MIME.get(ext, "audio/ogg")
    def _call():
        return _get_client().audio.transcriptions.create(
            file=(filename, audio_bytes, mime),
            model="whisper-large-v3-turbo",
            language=language,
            response_format="text",
        )
    result = await asyncio.to_thread(_call)
    return result.strip() if isinstance(result, str) else result.text.strip()

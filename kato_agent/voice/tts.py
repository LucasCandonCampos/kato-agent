import asyncio
import io
import re
from elevenlabs.client import ElevenLabs
import config
from calls.audio_utils import pcm16_to_ulaw8

_client: ElevenLabs | None = None

def _get_client() -> ElevenLabs:
    global _client
    if _client is None:
        _client = ElevenLabs(api_key=config.ELEVENLABS_API_KEY)
    return _client


_LAUGH_RE = re.compile(
    r'\b(?:ja|je|ji|ha|he|hi){2,}\b|'   # jajaja, jeje, haha, hehe etc.
    r'\b(?:a{2,}j{1,}a{2,}|j{1,}a{3,})\b|'  # aaajaa, jaaaa
    r'\blol\b|\blmao\b|\bxd\b',
    flags=re.IGNORECASE,
)

def _clean_for_tts(text: str) -> str:
    cleaned = text.replace("\n\n", " ").replace("\n", " ")
    cleaned = _LAUGH_RE.sub('', cleaned)
    return re.sub(r' {2,}', ' ', cleaned).strip()


def _elevenlabs_call(text: str, voice_id: str, output_format: str) -> bytes:
    audio_stream = _get_client().text_to_speech.convert(
        voice_id=voice_id,
        text=_clean_for_tts(text),
        model_id="eleven_flash_v2_5",
        output_format=output_format,
    )
    buf = io.BytesIO()
    for chunk in audio_stream:
        buf.write(chunk)
    return buf.getvalue()


async def synthesize(text: str, voice_id: str | None = None) -> bytes:
    """Synthesize text to OGG/Opus audio bytes via ElevenLabs Flash v2.5."""
    vid = voice_id or config.ELEVENLABS_SOFIA_VOICE_ID
    return await asyncio.to_thread(_elevenlabs_call, text, vid, "opus_48000_32")


async def synthesize_ulaw(text: str, voice_id: str | None = None) -> bytes:
    """
    Synthesize text to raw μ-law 8kHz bytes for Twilio PCMU.
    Uses pcm_16000 from ElevenLabs (known-clean raw PCM) then converts via G.711.
    """
    vid = voice_id or config.ELEVENLABS_SOFIA_VOICE_ID
    pcm_bytes = await asyncio.to_thread(_elevenlabs_call, text, vid, "pcm_16000")
    return pcm16_to_ulaw8(pcm_bytes, source_rate=16000, target_rate=8000)

"""
Twilio Media Streams WebSocket bridge: Twilio ↔ Álvaro voice AI.

End-of-utterance detection is two-tier (see calls/vad.py):
  "candidate" (~400ms silence): quick Groq transcription → check if thought is complete
  "done"      (~1000ms silence): fire regardless as fallback

This means a complete thought fires at ~600ms (400ms + 200ms Groq),
while a thinking pause needs a full second of silence to trigger — much
harder to false-positive on.

Protocol (Twilio JSON over WebSocket):
  Inbound:  {"event": "media",  "media": {"track": "inbound", "payload": "<b64 PCMU>"}}
  Outbound: {"event": "media",  "media": {"payload": "<b64 PCMU>"}}
            {"event": "clear",  "streamSid": "<sid>"}
"""
import asyncio
import base64
import json
import logging
import re

from fastapi import WebSocket, WebSocketDisconnect

from agent.brain import stream_call_response, stream_placement_call_response, generate_call_greeting
from voice.stt import transcribe
from voice.tts import synthesize_ulaw
from calls.vad import SilenceDetector
from calls.audio_utils import ulaw_to_wav

logger = logging.getLogger(__name__)

_pending: dict[str, tuple[str, str]] = {}  # key → (user_id, call_type)


def register_pending(key: str, user_id: str, call_type: str = "regular") -> None:
    _pending[key] = (user_id, call_type)


def pop_pending(key: str) -> str | None:
    """Return user_id only (backward compat)."""
    result = _pending.pop(key, None)
    return result[0] if isinstance(result, tuple) else result


def pop_pending_full(key: str) -> tuple[str | None, str]:
    """Return (user_id, call_type)."""
    result = _pending.pop(key, None)
    if result is None:
        return None, "regular"
    if isinstance(result, tuple):
        return result
    return result, "regular"


# ── Sentence completeness heuristic ──────────────────────────────────────────
# Words that indicate the speaker is mid-sentence if they appear last.
# Conjunctions, prepositions, articles, relative pronouns — in Spanish + English
# since callers may code-switch.
_INCOMPLETE_ENDINGS = frozenset({
    # Spanish conjunctions
    "y", "e", "o", "u", "ni", "pero", "sino", "aunque", "porque", "que",
    "si", "cuando", "mientras", "para", "como", "ya", "pues",
    # Spanish prepositions / articles
    "de", "del", "con", "en", "a", "al", "por", "ante", "bajo",
    "sobre", "tras", "sin", "entre", "hacia", "hasta",
    "el", "la", "los", "las", "un", "una", "unos", "unas",
    "este", "esta", "ese", "esa", "aquel", "aquella",
    "mi", "tu", "su", "nuestro", "vuestra", "lo",
    # Spanish verbs commonly followed by more content
    "es", "son", "está", "están", "hay", "tiene", "tienen",
    "quiero", "quiere", "voy", "vamos", "van", "puedo", "puede",
    "tengo", "tenemos",
    # English (code-switching)
    "and", "or", "but", "because", "that", "if", "when",
    "although", "while", "without", "for", "with", "in", "on",
    "at", "by", "the", "a", "an", "my", "your", "his", "her",
    "its", "our", "their", "this", "that", "these", "those",
    "i", "you", "he", "she", "we", "they", "it",
    "is", "are", "was", "were", "have", "has", "do", "does",
    "can", "could", "will", "would", "should", "want", "going",
})

_TRAILING_PUNCT = re.compile(r"[,.;:¿¡\"'()\[\]]+$")


def _seems_complete(text: str) -> bool:
    """
    Heuristic: does this transcription look like a complete thought?
    Used to decide early whether to fire a turn after the first silence tier.
    Errs on the side of 'complete' — the fallback 'done' tier catches the rest.
    """
    if not text:
        return False
    t = text.strip()
    # Clear sentence-ending punctuation
    if t and t[-1] in ".!?…":
        return True
    words = t.split()
    # Very short utterances (yes/no, fillers, one-word answers) are complete
    if len(words) <= 2:
        return True
    # Last word is a conjunction/preposition/article → mid-sentence
    last = _TRAILING_PUNCT.sub("", words[-1]).lower()
    if last in _INCOMPLETE_ENDINGS:
        return False
    # Default: assume complete
    return True


# ── WebSocket handler ─────────────────────────────────────────────────────────

async def _finalize_placement_call(user_id: str, transcripts: list[str]) -> None:
    """Run post-call assessment and send Álvaro's follow-up text."""
    from agent.placement import generate_placement_assessment
    from db import queries

    result = await generate_placement_assessment(user_id, transcripts)
    if not result:
        logger.warning(f"[placement] assessment returned nothing for {user_id[:8]}")
        return

    await queries.update_user(
        user_id,
        cefr_level=result["cefr_level"],
        language_score=result["language_score"],
        placement_call_done=1,
        placement_call_pending=0,
    )
    logger.info(
        f"[placement] done for {user_id[:8]}: "
        f"score={result['language_score']} cefr={result['cefr_level']} | "
        f"strengths={result.get('strengths')} | weakness={result.get('main_weakness')}"
    )

    note = result.get("alvaro_note", "")
    if note:
        try:
            from scheduler.jobs import _bot
            user = await queries.get_user_by_id(user_id)
            if user and _bot:
                await _bot.send_message(chat_id=user["telegram_id"], text=note)
                await queries.save_message(user_id, "assistant", note, "text")
        except Exception as e:
            logger.error(f"[placement] follow-up text failed: {e}")


async def handle_media_stream(ws: WebSocket) -> None:
    await ws.accept()

    stream_sid: str | None = None
    user_id:    str | None = None
    call_type:  str = "regular"
    user_transcripts: list[str] = []
    vad = SilenceDetector()
    is_speaking = False

    # ── helpers ──────────────────────────────────────────────────────────────

    async def _send(msg: str) -> None:
        try:
            await ws.send_text(msg)
        except Exception:
            pass

    async def clear_twilio() -> None:
        if stream_sid:
            await _send(json.dumps({"event": "clear", "streamSid": stream_sid}))

    async def send_audio(ulaw_data: bytes) -> None:
        """Push audio to Twilio in one message. Twilio handles playback timing."""
        await _send(json.dumps({
            "event": "media",
            "streamSid": stream_sid,
            "media": {"payload": base64.b64encode(ulaw_data).decode()},
        }))

    async def stream_turn(audio: bytes) -> None:
        """STT → stream Claude sentences → TTS each sentence immediately."""
        nonlocal is_speaking
        is_speaking = True
        try:
            wav = ulaw_to_wav(audio)
            transcript = await transcribe(wav, filename="call.wav")
            if not transcript:
                return
            logger.info(f"[call] user: {transcript}")

            # Silent pronunciation + grammar analysis in background
            if user_id:
                from agent import language_coach
                asyncio.create_task(language_coach.analyze_audio(
                    user_id, wav, transcript, modality="call", source_format="wav16k"
                ))

            # Accumulate transcripts for placement call post-assessment
            if call_type == "placement":
                user_transcripts.append(transcript)

            response_stream = (
                stream_placement_call_response(user_id, transcript)
                if call_type == "placement"
                else stream_call_response(user_id, transcript)
            )
            async for sentence in response_stream:
                sentence_clean = sentence.replace("\n\n", " ").replace("\n", " ").strip()
                if not sentence_clean:
                    continue
                logger.info(f"[call] álvaro: {sentence_clean}")
                ulaw = await synthesize_ulaw(sentence_clean)
                await send_audio(ulaw)

        except asyncio.CancelledError:
            logger.info("[call] turn cancelled by interruption")
            raise
        except Exception as e:
            logger.error(f"[call] stream_turn error: {e}")
        finally:
            is_speaking = False

    async def cancel_turn(task: asyncio.Task) -> None:
        """Cancel a running turn and wait up to 500ms for it to stop."""
        task.cancel()
        await asyncio.wait({task}, timeout=0.5)

    async def fire_turn(audio: bytes) -> None:
        """Cancel any running turn, flush Twilio, start new turn."""
        nonlocal _current_turn
        if _current_turn and not _current_turn.done():
            await cancel_turn(_current_turn)
            await clear_twilio()
        vad._reset()
        _current_turn = asyncio.create_task(stream_turn(audio))

    async def semantic_check(audio: bytes) -> None:
        """
        Quick completeness check after first silence tier.
        If the transcript looks complete, fire the turn early.
        If not, do nothing — wait for the second 'done' signal.
        """
        try:
            wav = ulaw_to_wav(audio)
            transcript = await transcribe(wav, filename="call.wav")
            logger.info(f"[call] semantic check: '{transcript}' → complete={_seems_complete(transcript)}")
            if _seems_complete(transcript):
                await fire_turn(audio)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[call] semantic check error: {e}")

    # ── main receive loop ─────────────────────────────────────────────────────

    _current_turn: asyncio.Task | None = None
    _check_task:   asyncio.Task | None = None

    try:
        while True:
            raw = await ws.receive_text()
            msg = json.loads(raw)
            event = msg.get("event")

            if event == "start":
                stream_sid = msg["start"]["streamSid"]
                call_sid   = msg["start"]["callSid"]

                uid1, ct1 = pop_pending_full(stream_sid)
                uid2, ct2 = pop_pending_full(call_sid)
                user_id   = uid1 or uid2
                call_type = ct1 if uid1 else ct2

                logger.info(
                    f"[call] stream started sid={stream_sid[:8]} "
                    f"user={user_id[:8] if user_id else '?'} type={call_type}"
                )

                if not user_id:
                    logger.warning("[call] no user_id — closing")
                    await ws.close()
                    return

                try:
                    if call_type == "placement":
                        greeting = "¡hola! soy álvaro. ¿qué tal, todo bien?"
                    else:
                        greeting = await generate_call_greeting(user_id)
                    greeting_ulaw = await synthesize_ulaw(greeting)
                    await send_audio(greeting_ulaw)
                except Exception as e:
                    logger.warning(f"[call] greeting TTS failed: {e}")

            elif event == "media":
                if not user_id:
                    continue

                pcmu = base64.b64decode(msg["media"]["payload"])
                status, audio = vad.process(pcmu)

                if status == "candidate":
                    # First silence tier: run semantic check concurrently
                    if _check_task and not _check_task.done():
                        _check_task.cancel()
                    _check_task = asyncio.create_task(semantic_check(audio))

                elif status == "resumed":
                    # User started talking again — cancel the pending check
                    if _check_task and not _check_task.done():
                        _check_task.cancel()
                        _check_task = None

                elif status == "done":
                    # Second silence tier: fire regardless of semantic check result
                    if _check_task and not _check_task.done():
                        _check_task.cancel()
                        _check_task = None
                    await fire_turn(audio)

            elif event == "stop":
                logger.info(f"[call] stream stopped (type={call_type})")
                if call_type == "placement" and user_id and user_transcripts:
                    asyncio.create_task(_finalize_placement_call(user_id, list(user_transcripts)))
                break

    except WebSocketDisconnect:
        logger.info("[call] WebSocket disconnected")
    except Exception as e:
        logger.error(f"[call] bridge error: {e}")
    finally:
        if _check_task and not _check_task.done():
            _check_task.cancel()
        if _current_turn and not _current_turn.done():
            _current_turn.cancel()

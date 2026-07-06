"""
Main message and voice note handlers (post-onboarding).
"""

import io
import re
import asyncio
import anthropic
import config
from datetime import datetime, timezone
from telegram import Update
from telegram.ext import ContextTypes
from db import queries
from agent.brain import get_response
from voice.stt import transcribe
from voice.tts import synthesize
from bot.utils import send_split, type_and_send


async def _is_call_request(text: str) -> bool:
    """Claude Haiku NLU: does the user want a phone call right now (immediate intent)?"""
    try:
        client = anthropic.AsyncAnthropic(api_key=config.CLAUDE_API_KEY)
        resp = await client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=5,
            messages=[{
                "role": "user",
                "content": (
                    "Does this message mean the person wants a phone call RIGHT NOW (immediate)? "
                    "Reply YES or NO only.\n"
                    "YES: 'llámame', 'call me', 'puedes llamarme', 'hazme una llamada', 'llámame ya', 'dale llámame'.\n"
                    "NO: 'llámame mañana', 'llámame cuando puedas', 'te llamo yo', 'podemos hablar otro día', 'llámame la próxima semana'.\n"
                    f"Message: \"{text}\""
                ),
            }],
        )
        answer = (resp.content[0].text if resp.content else "NO").strip().upper()
        return answer.startswith("YES")
    except Exception:
        lower = text.lower()
        return any(p in lower for p in {"llámame", "call me", "hazme una llamada"})


def _message_length_hint(text: str) -> str:
    words = len(text.split())
    if words <= 12:
        return "short"
    if words <= 40:
        return "medium"
    return "long"




# ── Call invite response parsing ─────────────────────────────────────────────

_YES_WORDS = {"sí", "si", "yes", "dale", "claro", "venga", "ok", "okay",
              "vamos", "bueno", "vale", "genial", "perfecto", "ahora", "ya",
              "listo", "ándale", "va", "por supuesto", "claro que sí"}
_NO_WORDS  = {"no", "paso", "nope", "luego", "later", "busy", "ocupado",
              "ahora no", "not now", "otro día", "no puedo", "cant", "cannot",
              "después", "despues", "ahorita no", "en otro momento"}
_DELAY_RE  = re.compile(
    r'(?:en|in|espera|wait)\s+(\d+)\s*(?:min(?:utos?)?|minutes?)',
    re.IGNORECASE,
)


def _parse_invite_response(text: str) -> tuple[bool, bool, int]:
    """
    Returns (wants_call, declined, delay_minutes).
    If ambiguous (neither), returns (False, False, 0) → fall through to Claude.
    """
    lower = text.lower().strip()

    # Delay first: "en 10 minutos", "in 10 min"
    m = _DELAY_RE.search(lower)
    if m:
        return True, False, int(m.group(1))

    # Explicit no
    words = set(lower.split())
    if words & _NO_WORDS or lower in _NO_WORDS:
        return False, True, 0

    # Explicit yes
    if words & _YES_WORDS:
        return True, False, 0

    return False, False, 0


async def _handle_placement_call_response(
    update: Update, user: dict, text: str
) -> bool:
    """
    If the user has a pending placement call offer, handle their yes/no.
    Returns True if we handled it (caller should return), False otherwise.
    """
    if not user.get("placement_call_pending"):
        return False
    if user.get("placement_call_done"):
        # Already done — clear the pending flag and fall through
        await queries.update_user(user["id"], placement_call_pending=0)
        return False

    lower = text.lower().strip()
    words = set(lower.split())

    delay_m = _DELAY_RE.search(lower)
    if delay_m:
        minutes = int(delay_m.group(1))
        await queries.update_user(user["id"], placement_call_pending=0)
        reply = f"perfecto, te llamo en {minutes} minutos 📞"
        await update.message.reply_text(reply)
        asyncio.create_task(_delayed_placement_call(user["id"], minutes))
        return True

    if words & _YES_WORDS or lower in _YES_WORDS:
        await queries.update_user(user["id"], placement_call_pending=0)
        await update.message.reply_text("ahora te llamo 📞")
        from calls.placer import place_call
        await place_call(user["id"], trigger_type="placement", call_type="placement")
        return True

    if words & _NO_WORDS or lower in _NO_WORDS:
        await queries.update_user(user["id"], placement_call_pending=0)
        # Let Claude respond naturally to the "no" — don't intercept
        return False

    # Ambiguous — let Claude reply, keep the flag active so they can still say yes later
    return False


async def _delayed_placement_call(user_id: str, minutes: int) -> None:
    await asyncio.sleep(minutes * 60)
    from calls.placer import place_call
    await place_call(user_id, trigger_type="placement_delayed", call_type="placement")


async def _handle_call_invite_response(
    update: Update, user: dict, text: str
) -> bool:
    """
    If the user has a pending call invite and their reply is a clear yes/no,
    handle it and return True. Return False if ambiguous (caller should proceed normally).
    """
    invite_until = user.get("call_invite_pending_until")
    if not invite_until:
        return False

    try:
        invite_dt = datetime.fromisoformat(invite_until)
        if invite_dt.tzinfo is None:
            invite_dt = invite_dt.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) >= invite_dt:
            # Expired — clear and fall through
            await queries.update_user(user["id"], call_invite_pending_until=None)
            return False
    except Exception:
        return False

    wants_call, declined, delay = _parse_invite_response(text)

    if declined:
        await queries.update_user(user["id"], call_invite_pending_until=None)
        return False  # let Claude respond naturally to "no"

    if wants_call:
        await queries.update_user(user["id"], call_invite_pending_until=None)
        from calls.placer import place_call

        if delay > 0:
            reply = f"perfecto, te llamo en {delay} minutos"
            await update.message.reply_text(reply)
            asyncio.create_task(_delayed_call(user["id"], delay))
        else:
            await update.message.reply_text("ahora te llamo 📞")
            await place_call(user["id"], trigger_type="invite_accepted")
        return True

    # Ambiguous — clear invite and let Claude handle it
    await queries.update_user(user["id"], call_invite_pending_until=None)
    return False


async def _delayed_call(user_id: str, minutes: int) -> None:
    await asyncio.sleep(minutes * 60)
    from calls.placer import place_call
    await place_call(user_id, trigger_type="invite_delayed")


# ── Main handlers ─────────────────────────────────────────────────────────────

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    user = await queries.get_user_by_telegram_id(telegram_id)

    if not user or not user.get("onboarding_complete"):
        await update.message.reply_text(
            "Oye, primero preséntate 😄 Manda /start para que nos conozcamos."
        )
        return

    text = update.message.text

    # Check for placement call pending response first (takes priority)
    if await _handle_placement_call_response(update, user, text):
        return

    # Check for regular call invite response
    if await _handle_call_invite_response(update, user, text):
        return

    # Explicit call requests
    if await _is_call_request(text):
        if not user.get("call_consent"):
            await update.message.reply_text(
                "Ay, nunca me diste permiso de llamarte 😅 "
                "Si quieres activar las llamadas, dime y lo arreglamos."
            )
            return
        if not user.get("phone_number"):
            await update.message.reply_text(
                "No tengo tu número todavía 🙈 ¿Me lo das? Con código de país, tipo +1 555 123 4567."
            )
            return
        await update.message.reply_text("ahora te llamo 📞")
        from calls.placer import place_call
        await place_call(user["id"], trigger_type="user_request")
        return

    length_hint = _message_length_hint(text)
    reply = await get_response(user["id"], text, modality="text", length_hint=length_hint)
    reply = reply.lower()
    await send_split(update.message, reply)

    # Silent background language analysis (fire-and-forget)
    from agent import language_coach
    asyncio.create_task(language_coach.analyze_text(user["id"], text, modality="text"))


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    user = await queries.get_user_by_telegram_id(telegram_id)

    if not user or not user.get("onboarding_complete"):
        await update.message.reply_text("Manda /start primero para que nos conozcamos 🙂")
        return

    await update.message.chat.send_action("record_voice")

    voice_file = await update.message.voice.get_file()
    audio_bytes = await voice_file.download_as_bytearray()
    transcript = await transcribe(bytes(audio_bytes), filename="voice.ogg")

    if not transcript:
        await update.message.reply_text("No escuché nada 🤔 ¿Puedes intentar de nuevo?")
        return

    # Silent background analysis before generating reply (audio_bytes still in scope)
    from agent import language_coach
    asyncio.create_task(language_coach.analyze_audio(
        user["id"], bytes(audio_bytes), transcript, modality="voice", source_format="ogg"
    ))

    reply_text = await get_response(user["id"], transcript, modality="voice")
    clean = reply_text.replace("\n\n", " ").replace("\n", " ")
    audio_reply = await synthesize(clean)
    await update.message.reply_voice(voice=io.BytesIO(audio_reply))

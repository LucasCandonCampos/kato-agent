import re
import anthropic
from datetime import datetime, timezone
from typing import AsyncIterator
from zoneinfo import ZoneInfo
import config
from db import queries
from agent.persona import build_system_prompt, extract_vocab_from_response
from agent.srs import flag_vocab_item
from agent.life_events import generate_daily_event, get_spain_date, get_spain_now


def _get_user_now(tz_str: str | None) -> datetime:
    try:
        tz = ZoneInfo(tz_str or "America/New_York")
    except Exception:
        tz = ZoneInfo("America/New_York")
    return datetime.now(tz)


def _compute_sleep_note(last_msg_time: str | None, user_now: datetime) -> str:
    """Return a note if the user texted late last night and is now up early — barely slept."""
    if not last_msg_time:
        return ""
    try:
        last = datetime.fromisoformat(last_msg_time)
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        last_local = last.astimezone(user_now.tzinfo)
    except Exception:
        return ""

    gap_h = (user_now - last_local).total_seconds() / 3600
    h_now  = user_now.hour
    h_last = last_local.hour

    # Late-night → early-morning pattern: texted after 22:00, now it's 5–11am, gap < 9h
    if h_last >= 22 and 5 <= h_now <= 11 and 2 <= gap_h <= 9:
        return (
            f"they texted you at {last_local.strftime('%H:%M')} last night "
            f"and now it's {user_now.strftime('%H:%M')} — about {int(gap_h)}h, barely slept."
        )
    return ""

_MODALITY_PREFIX: dict[str, str] = {
    "call":  "[llamada] ",
    "voice": "[nota de voz] ",
}


def _fmt_history(history: list[dict]) -> list[dict]:
    """
    Build Claude messages list. Modality prefixes go on USER messages only —
    assistant messages stay clean so Claude never learns to echo the tags in replies.
    TTS only synthesizes assistant content, so user-side prefixes are never spoken.
    """
    msgs = []
    for m in history:
        role = "user" if m["role"] == "user" else "assistant"
        if role == "user":
            prefix = _MODALITY_PREFIX.get(m.get("modality", "text"), "")
            content = prefix + m["content"]
        else:
            content = m["content"]
        msgs.append({"role": role, "content": content})
    return msgs


_client: anthropic.AsyncAnthropic | None = None

def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=config.CLAUDE_API_KEY)
    return _client


async def get_response(user_id: str, user_message: str, modality: str = "text", length_hint: str = "medium") -> str:
    user = await queries.get_user_by_id(user_id)
    memory_items = await queries.get_memory_items(user_id)
    history = await queries.get_recent_messages(user_id, limit=config.MESSAGE_HISTORY_LIMIT)
    due_vocab = await queries.get_due_vocab(user_id, limit=3)

    # Life events — lazy generate if today's hasn't been created yet
    spain_now = get_spain_now()
    today = spain_now.strftime("%Y-%m-%d")
    todays_event = await queries.get_todays_event(user_id, today)
    if not todays_event and user.get("persona_id") == "alvaro":
        todays_event = await generate_daily_event(user_id)

    recent_events = await queries.get_recent_events(user_id, days=7)
    active_arcs = await queries.get_active_arcs(user_id)

    user_now   = _get_user_now(user.get("timezone"))
    last_msg_t = await queries.get_last_user_message_time(user_id)
    sleep_note = _compute_sleep_note(last_msg_t, user_now)

    recent_texts = [m["content"] for m in history[-6:]]
    system_prompt = build_system_prompt(
        user, memory_items, due_vocab,
        recent_messages=recent_texts,
        recent_events=recent_events,
        active_arcs=active_arcs,
        modality=modality,
        length_hint=length_hint,
        spain_now=spain_now,
        user_now=user_now,
        sleep_note=sleep_note,
    )

    messages = _fmt_history(history)
    messages.append({"role": "user", "content": user_message})

    _token_cap = {"short": 120, "medium": 220, "long": 380}
    response = await _get_client().messages.create(
        model=config.CLAUDE_MODEL,
        max_tokens=_token_cap.get(length_hint, 220),
        temperature=1.0,
        system=system_prompt,
        messages=messages,
    )

    raw_text = (response.content[0].text if response.content else "").replace("—", ",").replace("–", ",")
    reply_text, vocab_item = extract_vocab_from_response(raw_text)

    await queries.save_message(user_id, "user", user_message, modality)
    await queries.save_message(user_id, "assistant", reply_text)

    if vocab_item:
        await flag_vocab_item(user_id, vocab_item.get("term", ""), vocab_item.get("translation", ""))

    count = await queries.get_messages_since_summary_count(user_id)
    if count >= config.MEMORY_UPDATE_INTERVAL:
        from agent.memory import update_memory
        await update_memory(user_id)

    await queries.prune_old_messages(user_id, keep=config.MESSAGE_PRUNE_KEEP)

    return reply_text


# Sentence boundary: period/!/? followed by space, or newline
_SENTENCE_END = re.compile(r'(?<=[.!?])\s+|\n')


async def _build_call_context(user_id: str) -> tuple[dict, str, list[dict]]:
    """Shared context building for call turns. Returns (user, system_prompt, history_messages)."""
    user = await queries.get_user_by_id(user_id)
    memory_items = await queries.get_memory_items(user_id)
    history = await queries.get_recent_messages(user_id, limit=config.MESSAGE_HISTORY_LIMIT)
    due_vocab = await queries.get_due_vocab(user_id, limit=3)

    spain_now = get_spain_now()
    today = spain_now.strftime("%Y-%m-%d")
    todays_event = await queries.get_todays_event(user_id, today)
    if not todays_event and user.get("persona_id") == "alvaro":
        todays_event = await generate_daily_event(user_id)

    recent_events = await queries.get_recent_events(user_id, days=7)
    active_arcs = await queries.get_active_arcs(user_id)
    user_now = _get_user_now(user.get("timezone"))
    last_msg_t = await queries.get_last_user_message_time(user_id)
    sleep_note = _compute_sleep_note(last_msg_t, user_now)

    system_prompt = build_system_prompt(
        user, memory_items, due_vocab,
        recent_messages=[m["content"] for m in history[-6:]],
        recent_events=recent_events,
        active_arcs=active_arcs,
        modality="call",
        length_hint="medium",
        spain_now=spain_now,
        user_now=user_now,
        sleep_note=sleep_note,
    )

    return user, system_prompt, _fmt_history(history)


async def generate_call_greeting(user_id: str) -> str:
    """
    Generate a context-aware opening line for when Álvaro calls the user.
    He called them — so he comes with energy and something to say, not a blank question.
    """
    user = await queries.get_user_by_id(user_id)
    memory_items = await queries.get_memory_items(user_id)

    name = ""
    for item in memory_items.get("fact", []):
        content = item["content"] if isinstance(item, dict) else item
        if "their name is" in content.lower():
            name = content.lower().split("their name is")[-1].strip().split()[0].capitalize()
            break

    interests = user.get("interests") or []
    interest_str = ", ".join(interests[:3]) if interests else ""

    context_parts = []
    if name:
        context_parts.append(f"their name is {name}")
    if interest_str:
        context_parts.append(f"they're into: {interest_str}")
    context = ". ".join(context_parts)

    try:
        resp = await _get_client().messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=60,
            messages=[{
                "role": "user",
                "content": (
                    f"you are álvaro from sevilla, 24. you just called a friend to catch up and practice spanish. {context}\n\n"
                    "write only the first thing you say when they pick up. you called them so you have something going on. "
                    "short and natural. sevillano style. no em dashes. no question marks at the start. lowercase only. "
                    "do NOT ask 'de qué quieres hablar' or 'qué quieres practicar'. come in with energy. "
                    "examples: 'oye tío, al final te pillé. ¿sabes lo que me pasó hoy?' "
                    "or 'buenas! te llamaba, acabo de ver algo que no me creo' "
                    f"or 'oye {name.lower() if name else 'tío'}, ¿a que no sabes de qué acabo de enterarme?'"
                ),
            }],
        )
        text = resp.content[0].text.strip() if resp.content else ""
        return text.replace("—", ",").replace("–", ",") or "oye, te pillé. ¿tienes un momento?"
    except Exception:
        return "oye, te pillé. ¿tienes un momento?"


async def stream_call_response(user_id: str, transcript: str) -> AsyncIterator[str]:
    """
    Async generator that streams Álvaro's call response sentence-by-sentence.
    Yields each complete sentence as soon as Claude produces it so TTS can start immediately.
    Saves the full exchange to DB after the stream completes.
    """
    user, system_prompt, history_msgs = await _build_call_context(user_id)
    history_msgs.append({"role": "user", "content": transcript})

    full_reply = ""
    buffer = ""

    vocab_start_seen = False

    async with _get_client().messages.stream(
        model=config.CLAUDE_MODEL,
        max_tokens=1024,
        temperature=1.0,
        system=system_prompt,
        messages=history_msgs,
    ) as stream:
        async for chunk in stream.text_stream:
            chunk = chunk.replace("—", ",").replace("–", ",")

            # Stop at VOCAB tag — it must never reach TTS
            if "[VOCAB:" in chunk:
                vocab_start_seen = True
                # Keep only the text before the tag for DB storage
                full_reply += chunk[:chunk.index("[VOCAB:")]
                break

            buffer += chunk
            full_reply += chunk

            # Yield any complete sentences from the buffer
            parts = _SENTENCE_END.split(buffer)
            if len(parts) > 1:
                for sentence in parts[:-1]:
                    sentence = sentence.strip()
                    if sentence:
                        yield sentence
                buffer = parts[-1]

            # Also yield if buffer is getting long (avoids waiting on rambling sentences)
            if len(buffer) > 180 and " " in buffer:
                # Break at the last space to keep words whole
                cut = buffer.rfind(" ")
                sentence = buffer[:cut].strip()
                buffer = buffer[cut + 1:]
                if sentence:
                    yield sentence

    # Yield any remaining text (skipped if we bailed early at a VOCAB tag)
    if not vocab_start_seen and buffer.strip():
        yield buffer.strip()

    # Persist the exchange
    if full_reply:
        reply_clean, vocab_item = extract_vocab_from_response(full_reply)
        await queries.save_message(user_id, "user", transcript, "call")
        await queries.save_message(user_id, "assistant", reply_clean, "call")
        if vocab_item:
            await flag_vocab_item(user_id, vocab_item.get("term", ""), vocab_item.get("translation", ""))
        count = await queries.get_messages_since_summary_count(user_id)
        if count >= config.MEMORY_UPDATE_INTERVAL:
            from agent.memory import update_memory
            await update_memory(user_id)
        await queries.prune_old_messages(user_id, keep=config.MESSAGE_PRUNE_KEEP)


async def stream_placement_call_response(user_id: str, transcript: str) -> AsyncIterator[str]:
    """
    Stream Álvaro's response during the onboarding placement call.
    Uses the adaptive assessment prompt instead of the regular persona prompt.
    """
    from agent.placement import build_placement_prompt

    user = await queries.get_user_by_id(user_id)
    system_prompt = build_placement_prompt(user or {})

    history = await queries.get_recent_messages(user_id, limit=20)
    history_msgs = _fmt_history(history)
    history_msgs.append({"role": "user", "content": transcript})

    full_reply = ""
    buffer = ""

    async with _get_client().messages.stream(
        model=config.CLAUDE_MODEL,
        max_tokens=600,
        temperature=1.0,
        system=system_prompt,
        messages=history_msgs,
    ) as stream:
        async for chunk in stream.text_stream:
            buffer += chunk
            full_reply += chunk

            parts = _SENTENCE_END.split(buffer)
            if len(parts) > 1:
                for sentence in parts[:-1]:
                    s = sentence.strip()
                    if s:
                        yield s
                buffer = parts[-1]

            if len(buffer) > 180 and " " in buffer:
                cut = buffer.rfind(" ")
                s = buffer[:cut].strip()
                buffer = buffer[cut + 1:]
                if s:
                    yield s

    if buffer.strip():
        yield buffer.strip()

    if full_reply:
        await queries.save_message(user_id, "user", transcript, "call")
        await queries.save_message(user_id, "assistant", full_reply.strip(), "call")


async def assess_placement(conversation_sample: str) -> str:
    """Assess CEFR level from a short text sample. Returns A1-C2."""
    try:
        response = await _get_client().messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=10,
            messages=[{
                "role": "user",
                "content": (
                    "You are a Spanish language assessment expert. "
                    "Based on this learner sample, assign a CEFR level: A1, A2, B1, B2, C1, or C2. "
                    "Reply with ONLY the level code.\n\n"
                    f"Sample:\n{conversation_sample}"
                )
            }],
        )
        text = response.content[0].text.strip().upper() if response.content else ""
        return text if text in {"A1", "A2", "B1", "B2", "C1", "C2"} else "B1"
    except Exception:
        return "B1"

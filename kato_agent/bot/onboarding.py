"""
Onboarding ConversationHandler.

Álvaro introduces himself in English, collects a profile through natural conversation,
then transitions the user into Spanish practice.

States:
  NAME         — user's name
  BACKGROUND   — where they're from / based
  AGE          — how old they are
  WHY_LEARN    — motivation for learning Spanish
  INTERESTS    — topics they like talking about
  TIMEZONE     — timezone picker (skipped if inferred from location)
  PHONE        — optional phone number
  CALL_CONSENT — opt in/out of calls
  CALL_DAYS    — preferred call days (if call_consent)
"""

import re
import asyncio
import anthropic
import config
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    ContextTypes,
    ConversationHandler,
    CommandHandler,
    MessageHandler,
    filters,
)
from db import queries
from agent.brain import get_response
from bot.utils import type_and_send

NAME, BACKGROUND, AGE, WHY_LEARN, INTERESTS, TIMEZONE, PHONE, CALL_CONSENT, CALL_DAYS = range(9)

TZ_MAP = {
    "🇺🇸 US East (ET)":      "America/New_York",
    "🇺🇸 US Central (CT)":   "America/Chicago",
    "🇺🇸 US Mountain (MT)":  "America/Denver",
    "🇺🇸 US West (PT)":      "America/Los_Angeles",
    "🇬🇧 UK / Ireland":       "Europe/London",
    "🇪🇺 Europe (CET)":       "Europe/Berlin",
    "🇲🇽 Mexico / Colombia":  "America/Mexico_City",
    "🇦🇷 South America":      "America/Argentina/Buenos_Aires",
}

CALL_DAYS_OPTIONS = {
    "Mon, Wed, Fri":    [0, 2, 4],
    "Tue, Thu, Sat":    [1, 3, 5],
    "Weekends":         [5, 6],
    "Mon – Fri":        [0, 1, 2, 3, 4],
    "Every day":        [0, 1, 2, 3, 4, 5, 6],
    "Just when I want": [],
}

_TZ_HINTS: dict[str, str] = {
    "new york": "America/New_York", "nyc": "America/New_York", "brooklyn": "America/New_York",
    "manhattan": "America/New_York", "boston": "America/New_York", "miami": "America/New_York",
    "atlanta": "America/New_York", "dc": "America/New_York", "washington": "America/New_York",
    "philadelphia": "America/New_York", "charlotte": "America/New_York", "virginia": "America/New_York",
    "chicago": "America/Chicago", "dallas": "America/Chicago", "houston": "America/Chicago",
    "austin": "America/Chicago", "san antonio": "America/Chicago", "minneapolis": "America/Chicago",
    "denver": "America/Denver", "salt lake": "America/Denver", "phoenix": "America/Phoenix",
    "los angeles": "America/Los_Angeles", "san francisco": "America/Los_Angeles",
    "seattle": "America/Los_Angeles", "portland": "America/Los_Angeles", "california": "America/Los_Angeles",
    "texas": "America/Chicago", "florida": "America/New_York", "new jersey": "America/New_York",
    "mexico": "America/Mexico_City", "cdmx": "America/Mexico_City", "guadalajara": "America/Mexico_City",
    "spain": "Europe/Madrid", "españa": "Europe/Madrid", "sevilla": "Europe/Madrid",
    "madrid": "Europe/Madrid", "barcelona": "Europe/Madrid", "valencia": "Europe/Madrid",
    "uk": "Europe/London", "england": "Europe/London", "london": "Europe/London",
    "ireland": "Europe/London", "scotland": "Europe/London",
    "canada": "America/Toronto", "toronto": "America/Toronto",
    "vancouver": "America/Los_Angeles", "montreal": "America/New_York",
    "argentina": "America/Argentina/Buenos_Aires", "buenos aires": "America/Argentina/Buenos_Aires",
    "colombia": "America/Bogota", "bogota": "America/Bogota",
    "brazil": "America/Sao_Paulo", "germany": "Europe/Berlin", "france": "Europe/Paris",
    "netherlands": "Europe/Berlin", "amsterdam": "Europe/Berlin",
    "australia": "Australia/Sydney", "sydney": "Australia/Sydney",
}


_ALVARO_VOICE = """you are álvaro, 24, from sevilla, software engineer. you are onboarding a new user into a spanish learning app.

your writing style:
- always lowercase, no capitals at all
- direct and dry, don't over-react, don't perform enthusiasm
- short sentences, real texting energy
- you have personality but you don't announce it
- you're not a chatbot, you're a person asking questions to get to know someone
- never use em dashes (—) or en dashes (–). use a comma, period, or nothing instead

important: you are writing in ENGLISH during onboarding. this is the only time you use english. do NOT switch to spanish."""


async def _step(
    extract_label: str,
    extract_rule: str,
    next_question: str,
    user_text: str,
    known: str = "",
) -> tuple[str | None, str]:
    """
    One Haiku call that extracts a value AND generates Álvaro's natural response.

    Returns (extracted_value, reply_text).
    extracted_value is None if the user didn't provide it clearly.
    """
    context_line = f"what you know so far: {known}\n\n" if known else ""
    prompt = (
        f"{_ALVARO_VOICE}\n\n"
        f"{context_line}"
        f"the user just sent a message. do two things:\n"
        f"1. extract: {extract_rule} — write it as \"{extract_label}: <value>\" or \"{extract_label}: UNCLEAR\"\n"
        f"2. write a short natural response (1-2 lines) that briefly reacts to what they said "
        f"and leads naturally into asking: \"{next_question}\"\n\n"
        f"format:\n"
        f"{extract_label}: <value or UNCLEAR>\n"
        f"REPLY: <your response>\n\n"
        f"user message: \"{user_text}\""
    )
    try:
        client = anthropic.AsyncAnthropic(api_key=config.CLAUDE_API_KEY)
        resp = await client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=150,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = (resp.content[0].text if resp.content else "").strip()

        extracted = None
        reply_lines: list[str] = []
        in_reply = False

        for line in raw.split("\n"):
            if line.startswith(f"{extract_label}:") and not in_reply:
                val = line[len(extract_label) + 1:].strip()
                if val and not val.upper().startswith("UNCLEAR"):
                    extracted = val
            elif line.startswith("REPLY:"):
                in_reply = True
                first = line[6:].strip()
                if first:
                    reply_lines.append(first)
            elif in_reply and line.strip():
                reply_lines.append(line.strip())

        reply = "\n".join(reply_lines).strip() or next_question
        reply = reply.replace("—", ",").replace("–", ",")
        return extracted, reply

    except Exception:
        return None, next_question


def _guess_timezone(text: str) -> str | None:
    padded = f" {text.lower()} "
    for hint, tz in _TZ_HINTS.items():
        if hint in padded:
            return tz
    return None


# ── /start ────────────────────────────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    telegram_id = update.effective_user.id

    if telegram_id not in config.ALLOWED_TELEGRAM_IDS:
        await update.message.reply_text("This bot is private.")
        return ConversationHandler.END

    existing = await queries.get_user_by_telegram_id(telegram_id)

    if existing and existing.get("onboarding_complete"):
        reply = await get_response(existing["id"], "Hola de nuevo!", modality="text")
        await type_and_send(update.message, reply)
        return ConversationHandler.END

    if not existing:
        existing = await queries.create_user(telegram_id)

    context.user_data["user_id"] = existing["id"]
    context.user_data["persona_id"] = "alvaro"
    await queries.update_user(existing["id"], persona_id="alvaro")

    await type_and_send(update.message, 
        "hey. i'm álvaro, 24, from sevilla, work in software engineering.\n\n"
        "i'm your spanish conversation partner. we practice through real conversation: "
        "texts, voice notes, calls. i track your mistakes in the background, "
        "adapt to your level as you improve, and send you a weekly breakdown of where you're at.\n\n"
        "i'm not a language app and i'm not going to be gentle about it. "
        "but if you actually show up, your spanish will get better.\n\n"
        "first things first. what's your name?"
    )
    return NAME


# ── Name ──────────────────────────────────────────────────────────────────────

async def name_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    extracted, reply = await _step(
        extract_label="NAME",
        extract_rule="the person's first name only, just the name, no other words",
        next_question="where are you from / where are you based?",
        user_text=text,
    )

    if not extracted:
        await type_and_send(update.message, "wait, what's your name?")
        return NAME

    name = extracted.strip().capitalize()
    context.user_data["name"] = name
    await queries.upsert_memory_item(context.user_data["user_id"], "fact", f"their name is {name}")

    await type_and_send(update.message, reply)
    return BACKGROUND


# ── Background ────────────────────────────────────────────────────────────────

async def background_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    name = context.user_data.get("name", "")

    extracted, reply = await _step(
        extract_label="LOCATION",
        extract_rule="the city, state, or country they mentioned, just the place name",
        next_question="how old are you?",
        user_text=text,
        known=f"name is {name}" if name else "",
    )

    location = extracted or text
    context.user_data["location"] = location
    await queries.upsert_memory_item(context.user_data["user_id"], "fact", f"based in / from: {location}")

    guessed_tz = _guess_timezone(text)
    if guessed_tz:
        context.user_data["timezone"] = guessed_tz
        context.user_data["timezone_auto"] = True
        await queries.update_user(context.user_data["user_id"], timezone=guessed_tz)

    await type_and_send(update.message, reply)
    return AGE


# ── Age ───────────────────────────────────────────────────────────────────────

async def age_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    name = context.user_data.get("name", "")
    location = context.user_data.get("location", "")

    extracted, reply = await _step(
        extract_label="AGE",
        extract_rule="the age as a number only",
        next_question="and what's your reason for learning spanish? traveling, family, work, moving somewhere, whatever it is",
        user_text=text,
        known=f"name is {name}, from {location}" if name else f"from {location}",
    )

    if not extracted:
        await type_and_send(update.message, "how old are you?")
        return AGE

    context.user_data["age"] = extracted
    await queries.upsert_memory_item(context.user_data["user_id"], "fact", f"{extracted} years old")

    await type_and_send(update.message, reply)
    return WHY_LEARN


# ── Why learn ─────────────────────────────────────────────────────────────────

async def why_learn_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    name = context.user_data.get("name", "")
    age = context.user_data.get("age", "")

    extracted, reply = await _step(
        extract_label="REASON",
        extract_rule="a short phrase summarizing why they want to learn spanish",
        next_question="what kinds of things do you like talking about? sports, music, food, travel, tech, movies. give me a few",
        user_text=text,
        known=f"name is {name}, {age} years old" if name else "",
    )

    reason = extracted or text
    await queries.upsert_memory_item(context.user_data["user_id"], "fact", f"learning spanish because: {reason}")

    await type_and_send(update.message, reply)
    return INTERESTS


# ── Interests ─────────────────────────────────────────────────────────────────

async def interests_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    interests = [i.strip() for i in re.split(r"[,;/\n]+", update.message.text) if i.strip()]
    await queries.update_user(context.user_data["user_id"], interests=interests)

    if context.user_data.get("timezone_auto"):
        return await _ask_phone(update, context)

    keyboard = [
        ["🇺🇸 US East (ET)", "🇺🇸 US Central (CT)"],
        ["🇺🇸 US Mountain (MT)", "🇺🇸 US West (PT)"],
        ["🇬🇧 UK / Ireland", "🇪🇺 Europe (CET)"],
        ["🇲🇽 Mexico / Colombia", "🇦🇷 South America"],
    ]
    await type_and_send(update.message, 
        "one more thing. what timezone are you in?",
        reply_markup=ReplyKeyboardMarkup(keyboard, one_time_keyboard=True, resize_keyboard=True),
    )
    return TIMEZONE


# ── Timezone ──────────────────────────────────────────────────────────────────

async def timezone_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    tz = TZ_MAP.get(update.message.text.strip(), "America/New_York")
    context.user_data["timezone"] = tz
    await queries.update_user(context.user_data["user_id"], timezone=tz)
    return await _ask_phone(update, context)


async def _ask_phone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await type_and_send(update.message, 
        "last thing. if you want me to call you for speaking practice, drop your number here. "
        "country code included, like +1 555 123 4567.\n\n"
        "if not, just send *skip*.",
        parse_mode="Markdown",
        reply_markup=ReplyKeyboardRemove(),
    )
    return PHONE


# ── Phone ─────────────────────────────────────────────────────────────────────

async def phone_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    import phonenumbers
    text = update.message.text.strip()

    if text.lower() in ("skip", "saltar", "no", "nope", "paso"):
        context.user_data["phone_number"] = None
        return await _ask_call_consent(update, context)

    try:
        parsed = phonenumbers.parse(text, None)
        if not phonenumbers.is_valid_number(parsed):
            raise ValueError
        e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
        await queries.update_user(context.user_data["user_id"], phone_number=e164)
        context.user_data["phone_number"] = e164
        return await _ask_call_consent(update, context)
    except Exception:
        await type_and_send(update.message, 
            "didn't get that. try with the country code: *+1 555 123 4567*. or send *skip*.",
            parse_mode="Markdown",
        )
        return PHONE


async def _ask_call_consent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not context.user_data.get("phone_number"):
        await _finish_onboarding(update, context, call_consent=False)
        return ConversationHandler.END

    await type_and_send(update.message, 
        "do you want me to call you sometimes for speaking practice? "
        "calls are in spanish. real conversation, no scripts.",
        reply_markup=ReplyKeyboardMarkup(
            [["yes, call me 📞", "no thanks"]], one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return CALL_CONSENT


# ── Call consent ──────────────────────────────────────────────────────────────

async def call_consent_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip().lower()
    call_consent = any(w in text for w in ("yes", "sí", "si", "call", "llámame", "llamame"))
    context.user_data["call_consent"] = call_consent
    await queries.update_user(context.user_data["user_id"], call_consent=call_consent)

    if call_consent:
        return await _ask_call_days(update, context)

    await _finish_onboarding(update, context, call_consent=False)
    return ConversationHandler.END


async def _ask_call_days(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    keyboard = [
        ["Mon, Wed, Fri", "Tue, Thu, Sat"],
        ["Weekends", "Mon – Fri"],
        ["Every day", "Just when I want"],
    ]
    await type_and_send(update.message, 
        "which days work?",
        reply_markup=ReplyKeyboardMarkup(keyboard, one_time_keyboard=True, resize_keyboard=True),
    )
    return CALL_DAYS


async def call_days_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    days = CALL_DAYS_OPTIONS.get(text, [])
    await queries.update_user(context.user_data["user_id"], call_days=days)
    await _finish_onboarding(update, context, call_consent=True, call_days=days)
    return ConversationHandler.END


# ── Finish ────────────────────────────────────────────────────────────────────

async def _finish_onboarding(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    call_consent: bool = False,
    call_days: list | None = None,
) -> None:
    user_id = context.user_data["user_id"]
    await queries.update_user(user_id, onboarding_complete=True)
    await queries.upsert_memory(user_id, "")

    name = context.user_data.get("name", "")
    has_phone = bool(context.user_data.get("phone_number"))
    offer_placement = call_consent and has_phone

    if offer_placement:
        await queries.update_user(user_id, placement_call_pending=1)
        await type_and_send(update.message, 
            f"alright{', ' + name if name else ''}, that's everything.\n\n"
            "before we get going, do you have ten minutes right now? "
            "i'd like to call you for a quick chat to get a proper read on your spanish. "
            "nothing formal, just a conversation. 📞\n\n"
            "up for it now, or better another time?",
            reply_markup=ReplyKeyboardRemove(),
        )
    else:
        if call_consent and call_days:
            call_line = "i'll message you on the days you picked to see if you want to call. 📞\n\n"
        elif call_consent:
            call_line = "call me whenever you want to practice speaking. 📞\n\n"
        else:
            call_line = ""

        await type_and_send(update.message, 
            f"alright{', ' + name if name else ''}, that's everything.\n\n"
            f"{call_line}"
            "from here we talk in spanish. i'll match your level and push you as you improve. "
            "don't worry about mistakes, just talk.\n\n"
            "¿empezamos?",
            reply_markup=ReplyKeyboardRemove(),
        )


# ── Cancel ────────────────────────────────────────────────────────────────────

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await type_and_send(update.message, 
        "no problem. send /start whenever you want to begin.",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


# ── Build handler ─────────────────────────────────────────────────────────────

def build_onboarding_handler() -> ConversationHandler:
    return ConversationHandler(
        entry_points=[CommandHandler("start", cmd_start)],
        states={
            NAME:         [MessageHandler(filters.TEXT & ~filters.COMMAND, name_reply)],
            BACKGROUND:   [MessageHandler(filters.TEXT & ~filters.COMMAND, background_reply)],
            AGE:          [MessageHandler(filters.TEXT & ~filters.COMMAND, age_reply)],
            WHY_LEARN:    [MessageHandler(filters.TEXT & ~filters.COMMAND, why_learn_reply)],
            INTERESTS:    [MessageHandler(filters.TEXT & ~filters.COMMAND, interests_reply)],
            TIMEZONE:     [MessageHandler(filters.TEXT & ~filters.COMMAND, timezone_reply)],
            PHONE:        [MessageHandler(filters.TEXT & ~filters.COMMAND, phone_reply)],
            CALL_CONSENT: [MessageHandler(filters.TEXT & ~filters.COMMAND, call_consent_reply)],
            CALL_DAYS:    [MessageHandler(filters.TEXT & ~filters.COMMAND, call_days_reply)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )

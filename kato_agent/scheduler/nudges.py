import random
import anthropic
import config
from db import queries
from agent.persona import PERSONAS

_client: anthropic.AsyncAnthropic | None = None

def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=config.CLAUDE_API_KEY)
    return _client

NUDGE_FORMATS = [
    "Send a casual question about something from their interests or life to spark a conversation.",
    "Share a funny or relatable observation about something in your life, then invite them to respond.",
    "Send a mini challenge: use a specific word in a sentence and ask them to do the same.",
    "Reference something specific from a recent conversation and continue it naturally.",
    "React to something trending (music, sports, pop culture) and ask their opinion.",
    "Complain about something mundane and funny, ask if they've experienced the same.",
]


async def generate_nudge(user: dict) -> str:
    memory = await queries.get_memory(user["id"])
    persona = PERSONAS["alvaro"]
    level = user.get("cefr_level", "B1")
    interests = user.get("interests") or []
    format_instruction = random.choice(NUDGE_FORMATS)

    response = await _get_client().messages.create(
        model=config.CLAUDE_MODEL,
        max_tokens=150,
        messages=[{
            "role": "user",
            "content": (
                f"You are {persona['name']}, texting a friend to nudge them to practice Spanish.\n\n"
                f"Their level: {level}\n"
                f"Their interests: {', '.join(interests) or 'not specified'}\n"
                f"What you know about them: {memory or 'not much yet'}\n\n"
                f"Your task: {format_instruction}\n\n"
                f"Write ONLY the message in Spanish, as you'd send it in a chat app. "
                f"Short (1-3 lines). Casual. In-character. No quotation marks."
            )
        }],
    )

    return response.content[0].text.strip() if response.content else "¡Oye! ¿Qué tal? 😄"


_CALL_INVITE_PROMPTS = [
    "You're reaching out casually to ask if they want to hop on a call to practice Spanish. Keep it very short and natural — one line, like you just thought of it.",
    "Suggest a quick call to practice. Sound relaxed, not scheduled. One line.",
    "Ask if they have a moment to talk — phrase it like you happen to have some free time right now.",
]


async def generate_weekly_recap(user: dict, stats: dict, error_summary: list[dict]) -> str:
    """Generate Álvaro's weekly language recap in character."""
    persona = PERSONAS["alvaro"]
    score = user.get("language_score") or 375
    score_change = stats.get("score_change", 0) or 0
    days_active = int(stats.get("days_active") or 0)
    call_count = int(stats.get("call_count") or 0)
    voice_count = int(stats.get("voice_count") or 0)
    text_count = int(stats.get("text_count") or 0)

    direction = "subiste" if score_change >= 0 else "bajaste"
    change_abs = abs(score_change)

    errors_text = ""
    if error_summary:
        lines = []
        for e in error_summary[:3]:
            et = (e.get("error_type") or "").replace("_", " ")
            ex = e.get("example_error", "")
            fix = e.get("example_correction", "")
            cnt = e.get("count", 0)
            lines.append(f'- {et}: {cnt}x (ej: "{ex}" → "{fix}")')
        errors_text = "\n".join(lines)

    prompt = (
        f"You are {persona['name']} from {persona.get('city', 'Spain')}.\n"
        f"Send your friend their weekly Spanish progress summary. Stay fully in character — "
        f"casual, direct, brutally honest, but genuine. No lecturing.\n\n"
        f"Their week:\n"
        f"- Practiced {days_active}/7 days | {text_count} texts, {voice_count} voice notes, {call_count} calls\n"
        f"- Score: {direction} {change_abs} puntos → {score}/1000\n"
        f"- Top errors this week:\n"
        f"{errors_text if errors_text else '  (no errors recorded — either very clean or barely practiced)'}\n\n"
        f"Write 3-5 lines in Spanish only. One specific actionable tip at the end.\n"
        f"If days_active ≤ 2: call them out directly — no sugarcoating.\n"
        f"If they improved a lot: acknowledge it but find something to push harder on.\n"
        f"No quotation marks. No emojis unless it genuinely fits your character."
    )

    resp = await _get_client().messages.create(
        model=config.CLAUDE_MODEL,
        max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
    )
    return resp.content[0].text.strip() if resp.content else "oye, ¿esta semana has practicado o qué?"


async def generate_call_invite(user: dict) -> str:
    persona = PERSONAS["alvaro"]
    level = user.get("cefr_level", "B1")
    prompt_instruction = random.choice(_CALL_INVITE_PROMPTS)

    response = await _get_client().messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=80,
        messages=[{
            "role": "user",
            "content": (
                f"You are {persona['name']} from {persona['city']}. "
                f"Their Spanish level: {level}. "
                f"{prompt_instruction}\n\n"
                f"Write ONLY the message in Spanish, in-character, very casual. "
                f"No quotation marks. No emoji unless it fits naturally."
            )
        }],
    )
    return response.content[0].text.strip() if response.content else "oye, ¿tienes un rato para hablar?"

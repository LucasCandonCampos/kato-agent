import json
import anthropic
import config
from db import queries

_client: anthropic.AsyncAnthropic | None = None

def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=config.CLAUDE_API_KEY)
    return _client

# Categories Claude is allowed to emit
VALID_CATEGORIES = {
    "fact",       # hard facts: name, job, city, age, family
    "opinion",    # things they believe or have argued ("thinks Madrid > Sevilla")
    "interest",   # specific things they're into beyond the onboarding list
    "episode",    # notable moments from conversations ("confused ser/estar badly")
    "grudge",     # things Álvaro is still annoyed about ("insisted flamenco was for tourists")
    "joke",       # inside jokes or recurring bits
    "preference", # specific likes/dislikes: food, music, teams, etc.
    "struggle",   # Spanish words or grammar they repeatedly mess up
}

EXTRACTION_PROMPT = """You extract structured memory items from a conversation transcript.

Return a JSON object with two keys:
- "add": array of {category, content} objects — new facts to remember
- "remove": array of {category, content} objects — items that are now outdated or contradicted

Categories you may use:
- fact       — hard facts: name, job, city, age, siblings, relationship status
- opinion    — beliefs or takes they expressed ("thinks Betis will win the liga")
- interest   — specific passions or hobbies mentioned
- episode    — notable moments ("completely blanked on the word 'nevera'", "told a good joke about Madrid")
- grudge     — things worth staying annoyed about ("kept saying American football is better than fútbol")
- joke       — inside jokes or recurring bits that landed
- preference — specific likes/dislikes: food, music, teams, places
- struggle   — Spanish words or grammar they repeatedly get wrong

Rules:
- Be specific. "likes music" is useless. "obsessed with Bad Bunny, listens on the way to work" is good.
- Each item is one clear, short sentence (max 15 words).
- Grudges must be specific provocations, not vague annoyances.
- Only add things that matter across future conversations. Skip filler.
- If something contradicts an existing item, put the old version in "remove" and new in "add".
- Return valid JSON only. No explanation.

Existing memory items:
{existing}

Conversation:
{transcript}"""


async def update_memory(user_id: str) -> None:
    messages = await queries.get_recent_messages(user_id, limit=40)
    if not messages:
        return

    existing_items = await queries.get_memory_items(user_id)
    # Flatten to {category: [content_str]} for the extraction prompt
    flat_items = {cat: [i["content"] for i in items] for cat, items in existing_items.items()}
    existing_str = json.dumps(flat_items, ensure_ascii=False, indent=2) if flat_items else "(none yet)"

    transcript = "\n".join(
        f"{'User' if m['role'] == 'user' else 'Álvaro'}: {m['content']}"
        for m in messages
    )

    try:
        response = await _get_client().messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=1024,
            messages=[{
                "role": "user",
                "content": EXTRACTION_PROMPT.format(
                    existing=existing_str,
                    transcript=transcript,
                ),
            }],
        )
        raw = response.content[0].text.strip() if response.content else ""
        # Strip markdown code fences if Claude wraps it
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
        data = json.loads(raw)
    except Exception:
        return

    for item in data.get("add", []):
        cat = item.get("category", "")
        content = item.get("content", "").strip()
        if cat in VALID_CATEGORIES and content:
            await queries.upsert_memory_item(user_id, cat, content)

    for item in data.get("remove", []):
        cat = item.get("category", "")
        content = item.get("content", "").strip()
        if cat and content:
            await queries.delete_memory_item(user_id, cat, content)

    await queries.reset_messages_since_summary(user_id)

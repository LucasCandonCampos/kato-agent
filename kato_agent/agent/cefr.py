from db import queries
from agent.brain import assess_placement


async def run_weekly_assessment(user_id: str) -> str | None:
    """Re-assess CEFR from recent messages. Updates DB if level changed. Returns new level or None."""
    messages = await queries.get_recent_messages(user_id, limit=50)
    if len(messages) < 10:
        return None

    user_messages = [m["content"] for m in messages if m["role"] == "user"]
    sample = "\n".join(user_messages[-30:])

    new_level = await assess_placement(sample)

    user = await queries.get_user_by_id(user_id)
    if user and user.get("cefr_level") != new_level:
        await queries.update_user(user_id, cefr_level=new_level)
        return new_level
    return None

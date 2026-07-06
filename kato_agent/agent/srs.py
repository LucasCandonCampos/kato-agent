from db import queries


async def flag_vocab_item(user_id: str, term: str, translation: str = "") -> None:
    if not term:
        return
    await queries.upsert_vocab_item(user_id, term.lower().strip(), translation)


async def record_review(vocab_id: str, quality: int) -> None:
    """quality: 0 (complete blackout) to 5 (perfect recall)."""
    await queries.update_vocab_after_review(vocab_id, quality)

import asyncio
import random
from telegram import Update, Message


def _typing_delay(text: str) -> float:
    """
    Return a realistic typing delay for a given text length.
    Roughly 30ms per character, ±20% jitter, capped at 4 seconds.
    Short messages never feel instant -- floor at 0.6s.
    """
    base = len(text) * 0.030
    jitter = random.uniform(-0.15, 0.20)
    return max(0.6, min(base + jitter, 4.0))


async def type_and_send(message: Message, text: str, **kwargs) -> None:
    """Show typing indicator, wait a realistic delay, then send."""
    await message.chat.send_action("typing")
    await asyncio.sleep(_typing_delay(text))
    await message.reply_text(text, **kwargs)


async def send_split(message: Message, reply: str) -> None:
    """
    Split on blank lines and send each paragraph as a separate bubble,
    each preceded by a realistic typing delay.
    """
    parts = [p.strip() for p in reply.split("\n\n") if p.strip()]
    if not parts:
        return
    for part in parts:
        await message.chat.send_action("typing")
        await asyncio.sleep(_typing_delay(part))
        await message.reply_text(part)

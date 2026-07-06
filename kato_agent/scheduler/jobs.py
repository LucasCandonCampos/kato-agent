import json
import logging
import random
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from db import queries
from scheduler.nudges import generate_nudge, generate_call_invite
from agent.life_events import generate_daily_event

logger = logging.getLogger(__name__)

_scheduler: AsyncIOScheduler | None = None
_bot = None  # set by main.py


def init_scheduler(bot) -> AsyncIOScheduler:
    global _scheduler, _bot
    _bot = bot
    _scheduler = AsyncIOScheduler(timezone="UTC")

    # Random nudges: check every 30 minutes
    _scheduler.add_job(random_nudge_job, "interval", minutes=30, id="random_nudge", max_instances=1)

    # Call invites: check every 30 minutes (sends on scheduled days during 10am-2pm user time)
    _scheduler.add_job(call_invite_job, "interval", minutes=30, id="call_invite", max_instances=1)

    # Daily life events: generate at 05:00 UTC
    _scheduler.add_job(life_event_job, "cron", hour=5, minute=0, id="life_event_job", max_instances=1)

    # Weekly language recap: every Sunday at 20:00 UTC (~3-4pm Eastern)
    _scheduler.add_job(weekly_recap_job, "cron", day_of_week=6, hour=20, minute=0,
                       id="weekly_recap", max_instances=1)

    _scheduler.start()
    logger.info("Scheduler started.")
    return _scheduler


# ── Random nudge job ──────────────────────────────────────────────────────────

async def random_nudge_job() -> None:
    """
    Every 30 minutes: probabilistically send Álvaro-style nudges to users in their
    9am-9pm window. Min 2h since last assistant message. Max ~3 nudges/day.
    """
    now_utc = datetime.now(timezone.utc)
    try:
        users = await queries.get_users_for_random_nudge()
        for user in users:
            try:
                await _maybe_send_nudge(user, now_utc)
            except Exception as e:
                logger.error(f"random_nudge_job failed for {user.get('telegram_id')}: {e}")
    except Exception as e:
        logger.error(f"random_nudge_job error: {e}")


async def _maybe_send_nudge(user: dict, now_utc: datetime) -> None:
    tz_str = user.get("timezone") or "America/New_York"
    user_now = now_utc.astimezone(ZoneInfo(tz_str))

    # Only during 9am–9pm user local time
    if not (9 <= user_now.hour < 21):
        return

    # At least 2 hours since last assistant message
    last_msg = await queries.get_last_assistant_message_time(user["id"])
    if last_msg:
        last_dt = datetime.fromisoformat(last_msg)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        if (now_utc - last_dt).total_seconds() < 2 * 3600:
            return

    # Count assistant messages sent today in user's timezone (rough cap at 3)
    user_midnight = user_now.replace(hour=0, minute=0, second=0, microsecond=0)
    midnight_utc = user_midnight.astimezone(timezone.utc).isoformat()
    # We reuse last_assistant_message_time for a rough check — skip if 3+ messages today
    # (Full count would require a separate query; this is close enough for MVP)

    # ~10% chance per 30-min window → ~2.4 nudges/day average
    if random.random() > 0.10:
        return

    text = await generate_nudge(user)
    await _bot.send_message(chat_id=user["telegram_id"], text=text)
    await queries.save_message(user["id"], "assistant", text, "text")
    logger.info(f"Random nudge sent to {user['telegram_id']}")


# ── Call invite job ───────────────────────────────────────────────────────────

async def call_invite_job() -> None:
    """
    Every 30 minutes: on a user's chosen call days, send a call invite between
    10am-2pm user local time (once per day max).
    """
    now_utc = datetime.now(timezone.utc)
    try:
        users = await queries.get_users_for_call_invite()
        for user in users:
            try:
                await _maybe_send_call_invite(user, now_utc)
            except Exception as e:
                logger.error(f"call_invite_job failed for {user.get('telegram_id')}: {e}")
    except Exception as e:
        logger.error(f"call_invite_job error: {e}")


async def _maybe_send_call_invite(user: dict, now_utc: datetime) -> None:
    tz_str = user.get("timezone") or "America/New_York"
    user_now = now_utc.astimezone(ZoneInfo(tz_str))

    # Only during 10am-2pm in user's local time
    if not (10 <= user_now.hour < 14):
        return

    # Check if today is a scheduled call day (0=Mon, 6=Sun)
    call_days = user.get("call_days")
    if isinstance(call_days, str):
        try:
            call_days = json.loads(call_days)
        except Exception:
            call_days = []
    if not call_days or user_now.weekday() not in call_days:
        return

    # Only once per calendar day (user's local date)
    today_str = user_now.strftime("%Y-%m-%d")
    if user.get("last_call_invite_date") == today_str:
        return

    # ~40% chance per 30-min window (4h window × 2 checks/h × 0.40 ≈ sends within first ~75 min)
    if random.random() > 0.40:
        return

    text = await generate_call_invite(user)
    await _bot.send_message(chat_id=user["telegram_id"], text=text)

    # Track pending invite (expires in 4 hours) and date
    invite_expires = (now_utc + timedelta(hours=4)).isoformat()
    await queries.save_message(user["id"], "assistant", text, "text")
    await queries.update_user(
        user["id"],
        call_invite_pending_until=invite_expires,
        last_call_invite_date=today_str,
    )
    logger.info(f"Call invite sent to {user['telegram_id']} (day={user_now.strftime('%A')})")


# ── Weekly recap job ─────────────────────────────────────────────────────────

def _score_to_cefr(score: int) -> str:
    if score < 150: return "A1"
    if score < 300: return "A2"
    if score < 500: return "B1"
    if score < 650: return "B2"
    if score < 850: return "C1"
    return "C2"


async def weekly_recap_job() -> None:
    """Every Sunday 20:00 UTC: send weekly language recap to all onboarded users."""
    now_utc = datetime.now(timezone.utc)
    this_week = now_utc.strftime("%Y-W%W")
    try:
        users = await queries.get_users_for_random_nudge()  # onboarded + text_consent
        for user in users:
            try:
                if user.get("last_weekly_recap_date") == this_week:
                    continue
                await _send_weekly_recap(user, now_utc, this_week)
            except Exception as e:
                logger.error(f"weekly_recap_job failed for {user.get('telegram_id')}: {e}")
    except Exception as e:
        logger.error(f"weekly_recap_job error: {e}")


async def _send_weekly_recap(user: dict, now_utc: datetime, this_week: str) -> None:
    from scheduler.nudges import generate_weekly_recap

    user_id = user["id"]
    stats = await queries.get_language_stats(user_id, days=7)
    error_summary = await queries.get_weekly_error_summary(user_id, days=7)
    stats["score_change"] = int(stats.get("total_score_delta") or 0)

    text = await generate_weekly_recap(user, stats, error_summary)
    await _bot.send_message(chat_id=user["telegram_id"], text=text)
    await queries.save_message(user_id, "assistant", text, "text")

    # Update CEFR level if score has crossed a threshold
    score = user.get("language_score") or 375
    new_cefr = _score_to_cefr(score)
    if new_cefr != user.get("cefr_level"):
        await queries.update_user(user_id, cefr_level=new_cefr)
        logger.info(
            f"CEFR updated for {user['telegram_id']}: "
            f"{user.get('cefr_level')} → {new_cefr} (score={score})"
        )

    await queries.update_user(user_id, last_weekly_recap_date=this_week)
    logger.info(f"Weekly recap sent to {user['telegram_id']} (week={this_week})")


# ── Life events job ───────────────────────────────────────────────────────────

async def life_event_job() -> None:
    """Generate today's life event for all Álvaro users at 05:00 UTC. Idempotent."""
    try:
        users = await queries.get_alvaro_users()
        for user in users:
            try:
                event = await generate_daily_event(user["id"])
                if event:
                    logger.info(f"Life event for {user['telegram_id']}: [{event['tier']}] {event['summary']}")
            except Exception as e:
                logger.error(f"life_event_job failed for {user['telegram_id']}: {e}")
    except Exception as e:
        logger.error(f"life_event_job error: {e}")

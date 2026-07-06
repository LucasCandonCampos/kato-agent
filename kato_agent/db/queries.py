import json
import uuid
from datetime import date, datetime, timezone, timedelta
from typing import Optional
from db.client import get_db


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

def _uid() -> str:
    return str(uuid.uuid4())

def _row(row) -> Optional[dict]:
    return dict(row) if row else None

def _rows(rows) -> list[dict]:
    return [dict(r) for r in rows]

def _loads_interests(user: Optional[dict]) -> Optional[dict]:
    if not user:
        return user
    for key in ("interests", "call_days"):
        if key in user and isinstance(user[key], str):
            try:
                user[key] = json.loads(user[key])
            except Exception:
                user[key] = []
    return user


# ── Users ─────────────────────────────────────────────────────────────────────

async def get_user_by_telegram_id(telegram_id: int) -> Optional[dict]:
    async with get_db() as db:
        async with db.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        ) as cur:
            return _loads_interests(_row(await cur.fetchone()))


async def get_user_by_id(user_id: str) -> Optional[dict]:
    async with get_db() as db:
        async with db.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ) as cur:
            return _loads_interests(_row(await cur.fetchone()))


async def create_user(telegram_id: int) -> dict:
    uid = _uid()
    async with get_db() as db:
        await db.execute(
            "INSERT INTO users (id, telegram_id) VALUES (?, ?)", (uid, telegram_id)
        )
        await db.commit()
        async with db.execute("SELECT * FROM users WHERE id = ?", (uid,)) as cur:
            return _loads_interests(_row(await cur.fetchone()))


async def update_user(user_id: str, **fields) -> None:
    if not fields:
        return
    if "interests" in fields and isinstance(fields["interests"], list):
        fields["interests"] = json.dumps(fields["interests"])
    if "call_days" in fields and isinstance(fields["call_days"], list):
        fields["call_days"] = json.dumps(fields["call_days"])
    if "text_consent" in fields:
        fields["text_consent"] = int(fields["text_consent"])
    if "call_consent" in fields:
        fields["call_consent"] = int(fields["call_consent"])
    if "onboarding_complete" in fields:
        fields["onboarding_complete"] = int(fields["onboarding_complete"])

    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [user_id]
    async with get_db() as db:
        await db.execute(f"UPDATE users SET {cols} WHERE id = ?", vals)
        await db.commit()


async def get_users_due_for_nudge() -> list[dict]:
    """Return users whose preferred_nudge_time (stored in their local HH:MM) matches now in their timezone."""
    from zoneinfo import ZoneInfo
    async with get_db() as db:
        async with db.execute(
            """SELECT * FROM users
               WHERE text_consent = 1
                 AND onboarding_complete = 1
                 AND preferred_nudge_time IS NOT NULL""",
        ) as cur:
            all_users = [_loads_interests(dict(r)) for r in await cur.fetchall()]

    now_utc = datetime.now(timezone.utc)
    due = []
    for user in all_users:
        tz_str = user.get("timezone") or "America/New_York"
        try:
            user_now = now_utc.astimezone(ZoneInfo(tz_str))
        except Exception:
            user_now = now_utc
        user_hhmm = user_now.strftime("%H:%M")
        pref = (user.get("preferred_nudge_time") or "")[:5]
        if pref and user_hhmm == pref:
            due.append(user)
    return due


async def get_last_assistant_message_time(user_id: str) -> Optional[str]:
    """Return created_at of the most recent assistant message."""
    async with get_db() as db:
        async with db.execute(
            """SELECT created_at FROM messages
               WHERE user_id = ? AND role = 'assistant'
               ORDER BY created_at DESC LIMIT 1""",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            return row["created_at"] if row else None


async def get_users_for_random_nudge() -> list[dict]:
    """Return all onboarded users with text_consent for random nudge evaluation."""
    async with get_db() as db:
        async with db.execute(
            "SELECT * FROM users WHERE text_consent = 1 AND onboarding_complete = 1",
        ) as cur:
            return [_loads_interests(dict(r)) for r in await cur.fetchall()]


async def get_users_for_call_invite() -> list[dict]:
    """Return users with call_consent, a phone number, and at least one call_day set."""
    async with get_db() as db:
        async with db.execute(
            """SELECT * FROM users
               WHERE call_consent = 1
                 AND onboarding_complete = 1
                 AND phone_number IS NOT NULL
                 AND call_days IS NOT NULL
                 AND call_days != '[]'""",
        ) as cur:
            return [_loads_interests(dict(r)) for r in await cur.fetchall()]


async def get_last_user_message_time(user_id: str) -> Optional[str]:
    """Return created_at of the most recent user-role message."""
    async with get_db() as db:
        async with db.execute(
            """SELECT created_at FROM messages
               WHERE user_id = ? AND role = 'user'
               ORDER BY created_at DESC LIMIT 1""",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            return row["created_at"] if row else None


# ── Memory ────────────────────────────────────────────────────────────────────

async def get_memory(user_id: str) -> str:
    async with get_db() as db:
        async with db.execute(
            "SELECT summary FROM memory WHERE user_id = ?", (user_id,)
        ) as cur:
            row = await cur.fetchone()
            return row["summary"] if row else ""


async def get_memory_items(user_id: str) -> dict[str, list[dict]]:
    """Return all memory items grouped by category, each as {content, created_at}."""
    async with get_db() as db:
        async with db.execute(
            "SELECT category, content, created_at FROM memory_items WHERE user_id = ? ORDER BY updated_at DESC",
            (user_id,),
        ) as cur:
            rows = await cur.fetchall()
    result: dict[str, list[dict]] = {}
    for row in rows:
        result.setdefault(row["category"], []).append(
            {"content": row["content"], "created_at": row["created_at"]}
        )
    return result


async def upsert_memory_item(user_id: str, category: str, content: str) -> None:
    async with get_db() as db:
        await db.execute(
            """INSERT INTO memory_items (id, user_id, category, content, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(user_id, category, content)
               DO UPDATE SET updated_at = excluded.updated_at""",
            (_uid(), user_id, category, content, _now()),
        )
        await db.commit()


async def delete_memory_item(user_id: str, category: str, content: str) -> None:
    async with get_db() as db:
        await db.execute(
            "DELETE FROM memory_items WHERE user_id = ? AND category = ? AND content = ?",
            (user_id, category, content),
        )
        await db.commit()


async def upsert_memory(user_id: str, summary: str) -> None:
    async with get_db() as db:
        await db.execute(
            """INSERT INTO memory (user_id, summary, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET summary = excluded.summary, updated_at = excluded.updated_at""",
            (user_id, summary, _now()),
        )
        await db.commit()


# ── Messages ──────────────────────────────────────────────────────────────────

async def get_recent_messages(user_id: str, limit: int = 20) -> list[dict]:
    async with get_db() as db:
        async with db.execute(
            """SELECT role, content, modality, created_at FROM messages
               WHERE user_id = ?
               ORDER BY created_at DESC LIMIT ?""",
            (user_id, limit),
        ) as cur:
            rows = await cur.fetchall()
            return list(reversed(_rows(rows)))


async def save_message(user_id: str, role: str, content: str, modality: str = "text") -> None:
    async with get_db() as db:
        await db.execute(
            "INSERT INTO messages (id, user_id, role, content, modality) VALUES (?, ?, ?, ?, ?)",
            (_uid(), user_id, role, content, modality),
        )
        await db.execute(
            "UPDATE users SET messages_since_summary = messages_since_summary + 1 WHERE id = ?",
            (user_id,),
        )
        await db.commit()


async def get_messages_since_summary_count(user_id: str) -> int:
    async with get_db() as db:
        async with db.execute(
            "SELECT messages_since_summary FROM users WHERE id = ?", (user_id,)
        ) as cur:
            row = await cur.fetchone()
            return row["messages_since_summary"] if row else 0


async def reset_messages_since_summary(user_id: str) -> None:
    async with get_db() as db:
        await db.execute(
            "UPDATE users SET messages_since_summary = 0 WHERE id = ?", (user_id,)
        )
        await db.commit()


async def clear_history(user_id: str) -> None:
    async with get_db() as db:
        await db.execute("DELETE FROM messages WHERE user_id = ?", (user_id,))
        await db.execute("DELETE FROM memory WHERE user_id = ?", (user_id,))
        await db.execute("DELETE FROM memory_items WHERE user_id = ?", (user_id,))
        await db.execute("DELETE FROM life_events WHERE user_id = ?", (user_id,))
        await db.execute("DELETE FROM life_arcs WHERE user_id = ?", (user_id,))
        await db.execute(
            "UPDATE users SET messages_since_summary = 0 WHERE id = ?", (user_id,)
        )
        await db.commit()


# ── Life Events ───────────────────────────────────────────────────────────────

async def get_todays_event(user_id: str, today: str) -> Optional[dict]:
    async with get_db() as db:
        async with db.execute(
            "SELECT * FROM life_events WHERE user_id = ? AND event_date = ?",
            (user_id, today),
        ) as cur:
            return _row(await cur.fetchone())


async def get_recent_events(user_id: str, days: int = 7) -> list[dict]:
    async with get_db() as db:
        async with db.execute(
            """SELECT * FROM life_events WHERE user_id = ?
               ORDER BY event_date DESC LIMIT ?""",
            (user_id, days),
        ) as cur:
            rows = await cur.fetchall()
            return list(reversed(_rows(rows)))


async def save_life_event(
    user_id: str, event_date: str, tier: str, category: str,
    summary: str, detail: str, arc_id: Optional[str] = None,
) -> dict:
    uid = _uid()
    async with get_db() as db:
        await db.execute(
            """INSERT INTO life_events (id, user_id, event_date, tier, category, summary, detail, arc_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, event_date) DO UPDATE SET
                 tier=excluded.tier, category=excluded.category,
                 summary=excluded.summary, detail=excluded.detail, arc_id=excluded.arc_id""",
            (uid, user_id, event_date, tier, category, summary, detail, arc_id),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM life_events WHERE user_id = ? AND event_date = ?",
            (user_id, event_date),
        ) as cur:
            return _row(await cur.fetchone())


async def get_active_arcs(user_id: str) -> list[dict]:
    async with get_db() as db:
        async with db.execute(
            "SELECT * FROM life_arcs WHERE user_id = ? AND status = 'active' ORDER BY started_at",
            (user_id,),
        ) as cur:
            return _rows(await cur.fetchall())


async def save_life_arc(
    user_id: str, arc_type: str, title: str, detail: str,
) -> dict:
    uid = _uid()
    now = _now()
    async with get_db() as db:
        await db.execute(
            """INSERT INTO life_arcs (id, user_id, arc_type, title, detail, started_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (uid, user_id, arc_type, title, detail, now),
        )
        await db.commit()
        async with db.execute("SELECT * FROM life_arcs WHERE id = ?", (uid,)) as cur:
            return _row(await cur.fetchone())


async def resolve_life_arc(arc_id: str) -> None:
    async with get_db() as db:
        await db.execute(
            "UPDATE life_arcs SET status = 'resolved', resolved_at = ? WHERE id = ?",
            (_now(), arc_id),
        )
        await db.commit()


async def get_alvaro_users() -> list[dict]:
    """Return all onboarded users with Álvaro persona (for scheduler)."""
    async with get_db() as db:
        async with db.execute(
            "SELECT * FROM users WHERE persona_id = 'alvaro' AND onboarding_complete = 1",
        ) as cur:
            return [_loads_interests(dict(r)) for r in await cur.fetchall()]


async def prune_old_messages(user_id: str, keep: int = 50) -> None:
    async with get_db() as db:
        async with db.execute(
            """SELECT id FROM messages WHERE user_id = ?
               ORDER BY created_at DESC LIMIT -1 OFFSET ?""",
            (user_id, keep),
        ) as cur:
            old_ids = [r["id"] for r in await cur.fetchall()]
        if old_ids:
            placeholders = ",".join("?" * len(old_ids))
            await db.execute(f"DELETE FROM messages WHERE id IN ({placeholders})", old_ids)
            await db.commit()


# ── Vocab / SRS ───────────────────────────────────────────────────────────────

async def get_due_vocab(user_id: str, limit: int = 3) -> list[dict]:
    today = date.today().isoformat()
    async with get_db() as db:
        async with db.execute(
            """SELECT * FROM vocab
               WHERE user_id = ? AND next_review_at <= ?
               ORDER BY next_review_at LIMIT ?""",
            (user_id, today, limit),
        ) as cur:
            return _rows(await cur.fetchall())


async def upsert_vocab_item(user_id: str, term: str, translation: str = "") -> None:
    async with get_db() as db:
        await db.execute(
            """INSERT INTO vocab (id, user_id, term, translation)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(user_id, term) DO NOTHING""",
            (_uid(), user_id, term, translation),
        )
        await db.commit()


async def update_vocab_after_review(vocab_id: str, quality: int) -> None:
    async with get_db() as db:
        async with db.execute("SELECT * FROM vocab WHERE id = ?", (vocab_id,)) as cur:
            item = _row(await cur.fetchone())
        if not item:
            return

        ef = item["sm2_easiness"]
        interval = item["sm2_interval"]
        reps = item["sm2_repetitions"]

        if quality >= 3:
            interval = 1 if reps == 0 else (6 if reps == 1 else round(interval * ef))
            reps += 1
        else:
            interval, reps = 1, 0

        ef = max(1.3, ef + 0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02))
        next_review = (date.today() + timedelta(days=interval)).isoformat()

        await db.execute(
            """UPDATE vocab SET sm2_easiness=?, sm2_interval=?, sm2_repetitions=?, next_review_at=?
               WHERE id=?""",
            (ef, interval, reps, next_review, vocab_id),
        )
        await db.commit()


# ── Scheduled Calls ───────────────────────────────────────────────────────────

async def create_scheduled_call(user_id: str, scheduled_for: str, trigger_type: str) -> dict:
    uid = _uid()
    async with get_db() as db:
        await db.execute(
            "INSERT INTO scheduled_calls (id, user_id, scheduled_for, trigger_type) VALUES (?, ?, ?, ?)",
            (uid, user_id, scheduled_for, trigger_type),
        )
        await db.commit()
        async with db.execute("SELECT * FROM scheduled_calls WHERE id = ?", (uid,)) as cur:
            return _row(await cur.fetchone())


async def get_pending_calls() -> list[dict]:
    now = _now()
    async with get_db() as db:
        async with db.execute(
            """SELECT sc.*, u.telegram_id, u.phone_number, u.cefr_level, u.persona_id
               FROM scheduled_calls sc JOIN users u ON sc.user_id = u.id
               WHERE sc.status = 'pending' AND sc.scheduled_for <= ?""",
            (now,),
        ) as cur:
            return _rows(await cur.fetchall())


# ── Language Assessment ───────────────────────────────────────────────────────

async def save_language_analysis(
    user_id: str, modality: str, raw_input: str, word_count: int,
    error_count: int, score_delta: int, grammar_score, vocab_score, pronunciation_score,
) -> str:
    """Save one interaction analysis. Returns the new row id."""
    uid = _uid()
    async with get_db() as db:
        await db.execute(
            """INSERT INTO language_analyses
               (id, user_id, modality, raw_input, word_count, error_count, score_delta,
                grammar_score, vocab_score, pronunciation_score)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uid, user_id, modality, raw_input, word_count, error_count, score_delta,
             grammar_score, vocab_score, pronunciation_score),
        )
        await db.commit()
    return uid


async def save_language_errors(analysis_id: str, user_id: str, errors: list[dict]) -> None:
    if not errors:
        return
    async with get_db() as db:
        for err in errors:
            await db.execute(
                """INSERT INTO language_errors
                   (id, analysis_id, user_id, error_type, error_text, correction, explanation, severity)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (_uid(), analysis_id, user_id,
                 err.get("type", "unknown"),
                 err.get("error_text", ""),
                 err.get("correction", ""),
                 err.get("explanation"),
                 err.get("severity", "minor")),
            )
        await db.commit()


async def get_recent_error_types(user_id: str, days: int = 30) -> list[tuple[str, int]]:
    """Return (error_type, count) pairs for errors in the last N days, ordered by count desc."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    async with get_db() as db:
        async with db.execute(
            """SELECT error_type, COUNT(*) as cnt
               FROM language_errors
               WHERE user_id = ? AND created_at >= ?
               GROUP BY error_type
               ORDER BY cnt DESC""",
            (user_id, since),
        ) as cur:
            return [(r["error_type"], r["cnt"]) for r in await cur.fetchall()]


async def get_weekly_error_summary(user_id: str, days: int = 7) -> list[dict]:
    """Top error types with count + one example, for the weekly recap."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    async with get_db() as db:
        async with db.execute(
            """SELECT error_type, COUNT(*) as count,
                      MAX(error_text) as example_error,
                      MAX(correction) as example_correction
               FROM language_errors
               WHERE user_id = ? AND created_at >= ?
               GROUP BY error_type
               ORDER BY count DESC
               LIMIT 5""",
            (user_id, since),
        ) as cur:
            return _rows(await cur.fetchall())


async def get_language_stats(user_id: str, days: int = 7) -> dict:
    """Aggregate stats for the weekly recap."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    async with get_db() as db:
        async with db.execute(
            """SELECT
                COUNT(*) as total_analyses,
                SUM(CASE WHEN modality = 'call'  THEN 1 ELSE 0 END) as call_count,
                SUM(CASE WHEN modality = 'voice' THEN 1 ELSE 0 END) as voice_count,
                SUM(CASE WHEN modality = 'text'  THEN 1 ELSE 0 END) as text_count,
                COALESCE(SUM(score_delta), 0) as total_score_delta,
                COUNT(DISTINCT DATE(created_at)) as days_active,
                AVG(grammar_score) as avg_grammar,
                AVG(vocab_score) as avg_vocab,
                AVG(pronunciation_score) as avg_pronunciation
               FROM language_analyses
               WHERE user_id = ? AND created_at >= ?""",
            (user_id, since),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else {}


async def get_todays_score_delta_sum(user_id: str) -> int:
    """Sum of score deltas applied today (UTC) — used for daily ±50 cap."""
    today = datetime.now(timezone.utc).date().isoformat()
    async with get_db() as db:
        async with db.execute(
            """SELECT COALESCE(SUM(score_delta), 0) as total
               FROM language_analyses
               WHERE user_id = ? AND DATE(created_at) = ?""",
            (user_id, today),
        ) as cur:
            row = await cur.fetchone()
            return int(row["total"]) if row else 0


async def update_language_score(user_id: str, new_score: int) -> None:
    async with get_db() as db:
        await db.execute(
            "UPDATE users SET language_score = ? WHERE id = ?", (new_score, user_id)
        )
        await db.commit()


async def reset_user(user_id: str) -> None:
    """Wipe all per-user data and reset to pre-onboarding state."""
    async with get_db() as db:
        for table in ("messages", "memory_items", "language_analyses",
                      "language_errors", "life_events", "life_arcs",
                      "vocab", "scheduled_calls"):
            await db.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        await db.execute(
            "UPDATE memory SET summary = '', updated_at = ? WHERE user_id = ?",
            (_now(), user_id),
        )
        await db.execute(
            """UPDATE users SET
               onboarding_complete = 0,
               language_score = NULL,
               cefr_level = 'B1',
               placement_call_done = 0,
               placement_call_pending = 0,
               messages_since_summary = 0,
               nudge_streak = 0,
               last_nudge_reply_at = NULL,
               call_invite_pending_until = NULL,
               last_weekly_recap_date = NULL
               WHERE id = ?""",
            (user_id,),
        )
        await db.commit()


async def cleanup_stale_struggles(user_id: str, active_content: set) -> None:
    """Remove struggle memory items that are no longer in the active set."""
    async with get_db() as db:
        async with db.execute(
            "SELECT id, content FROM memory_items WHERE user_id = ? AND category = 'struggle'",
            (user_id,),
        ) as cur:
            rows = await cur.fetchall()
        for row in rows:
            if row["content"] not in active_content:
                await db.execute("DELETE FROM memory_items WHERE id = ?", (row["id"],))
        await db.commit()


# ── Scheduled Calls ───────────────────────────────────────────────────────────

async def update_call_status(call_id: str, status: str, telnyx_call_id: str = None) -> None:
    async with get_db() as db:
        if telnyx_call_id:
            await db.execute(
                "UPDATE scheduled_calls SET status=?, telnyx_call_id=? WHERE id=?",
                (status, telnyx_call_id, call_id),
            )
        else:
            await db.execute(
                "UPDATE scheduled_calls SET status=? WHERE id=?", (status, call_id)
            )
        await db.commit()

from contextlib import asynccontextmanager
import aiosqlite
import config


@asynccontextmanager
async def get_db():
    async with aiosqlite.connect(config.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        yield db


async def init_db() -> None:
    """Create all tables on first run."""
    async with get_db() as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id                      TEXT PRIMARY KEY,
                telegram_id             INTEGER UNIQUE NOT NULL,
                phone_number            TEXT,
                target_language         TEXT DEFAULT 'es',
                dialect                 TEXT DEFAULT 'mx',
                cefr_level              TEXT DEFAULT 'B1',
                interests               TEXT DEFAULT '[]',
                timezone                TEXT DEFAULT 'America/New_York',
                preferred_nudge_time    TEXT,
                preferred_call_time     TEXT,
                text_consent            INTEGER DEFAULT 1,
                call_consent            INTEGER DEFAULT 0,
                persona_id              TEXT DEFAULT 'alvaro',
                onboarding_complete     INTEGER DEFAULT 0,
                nudge_streak            INTEGER DEFAULT 0,
                last_nudge_reply_at     TEXT,
                messages_since_summary  INTEGER DEFAULT 0,
                created_at              TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS memory (
                user_id     TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                summary     TEXT NOT NULL DEFAULT '',
                updated_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS memory_items (
                id          TEXT PRIMARY KEY,
                user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                category    TEXT NOT NULL,
                content     TEXT NOT NULL,
                created_at  TEXT DEFAULT (datetime('now')),
                updated_at  TEXT DEFAULT (datetime('now')),
                UNIQUE(user_id, category, content)
            );

            CREATE INDEX IF NOT EXISTS idx_memory_items_user
                ON memory_items(user_id, category);

            CREATE TABLE IF NOT EXISTS vocab (
                id                TEXT PRIMARY KEY,
                user_id           TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                term              TEXT NOT NULL,
                translation       TEXT DEFAULT '',
                sm2_easiness      REAL DEFAULT 2.5,
                sm2_interval      INTEGER DEFAULT 1,
                sm2_repetitions   INTEGER DEFAULT 0,
                next_review_at    TEXT DEFAULT (date('now')),
                UNIQUE(user_id, term)
            );

            CREATE TABLE IF NOT EXISTS messages (
                id          TEXT PRIMARY KEY,
                user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                role        TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                content     TEXT NOT NULL,
                modality    TEXT DEFAULT 'text' CHECK (modality IN ('text', 'voice', 'call')),
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_messages_user_created
                ON messages(user_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS scheduled_calls (
                id              TEXT PRIMARY KEY,
                user_id         TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                scheduled_for   TEXT NOT NULL,
                status          TEXT DEFAULT 'pending',
                trigger_type    TEXT NOT NULL,
                telnyx_call_id  TEXT,
                created_at      TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_scheduled_calls_pending
                ON scheduled_calls(scheduled_for) WHERE status = 'pending';

            CREATE TABLE IF NOT EXISTS life_arcs (
                id          TEXT PRIMARY KEY,
                user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                arc_type    TEXT NOT NULL,
                title       TEXT NOT NULL,
                status      TEXT DEFAULT 'active',
                detail      TEXT NOT NULL,
                started_at  TEXT NOT NULL,
                resolved_at TEXT,
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_life_arcs_user
                ON life_arcs(user_id, status);

            CREATE TABLE IF NOT EXISTS life_events (
                id          TEXT PRIMARY KEY,
                user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                event_date  TEXT NOT NULL,
                tier        TEXT NOT NULL,
                category    TEXT NOT NULL,
                summary     TEXT NOT NULL,
                detail      TEXT NOT NULL,
                arc_id      TEXT REFERENCES life_arcs(id),
                created_at  TEXT DEFAULT (datetime('now')),
                UNIQUE(user_id, event_date)
            );

            CREATE INDEX IF NOT EXISTS idx_life_events_user_date
                ON life_events(user_id, event_date DESC);
        """)

        await db.executescript("""
            CREATE TABLE IF NOT EXISTS language_analyses (
                id                  TEXT PRIMARY KEY,
                user_id             TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                modality            TEXT NOT NULL,
                raw_input           TEXT NOT NULL,
                word_count          INTEGER DEFAULT 0,
                error_count         INTEGER DEFAULT 0,
                score_delta         INTEGER DEFAULT 0,
                grammar_score       REAL,
                vocab_score         REAL,
                pronunciation_score REAL,
                created_at          TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_lang_analyses_user
                ON language_analyses(user_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS language_errors (
                id          TEXT PRIMARY KEY,
                analysis_id TEXT NOT NULL REFERENCES language_analyses(id) ON DELETE CASCADE,
                user_id     TEXT NOT NULL,
                error_type  TEXT NOT NULL,
                error_text  TEXT NOT NULL,
                correction  TEXT NOT NULL,
                explanation TEXT,
                severity    TEXT DEFAULT 'minor',
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_lang_errors_user
                ON language_errors(user_id, created_at DESC);

            CREATE INDEX IF NOT EXISTS idx_lang_errors_type
                ON language_errors(user_id, error_type, created_at DESC);
        """)

        # Schema migrations — idempotent, safe to run on existing DBs
        for stmt in [
            "ALTER TABLE users ADD COLUMN call_days TEXT DEFAULT '[]'",
            "ALTER TABLE users ADD COLUMN call_invite_pending_until TEXT",
            "ALTER TABLE users ADD COLUMN last_call_invite_date TEXT",
            "ALTER TABLE users ADD COLUMN language_score INTEGER",
            "ALTER TABLE users ADD COLUMN last_weekly_recap_date TEXT",
            "ALTER TABLE users ADD COLUMN placement_call_pending INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN placement_call_done INTEGER DEFAULT 0",
        ]:
            try:
                await db.execute(stmt)
            except Exception:
                pass  # column already exists

        # Seed language_score from cefr_level for existing users
        await db.execute("""
            UPDATE users SET language_score = CASE cefr_level
                WHEN 'A1' THEN 100  WHEN 'A2' THEN 225  WHEN 'B1' THEN 375
                WHEN 'B2' THEN 575  WHEN 'C1' THEN 750  WHEN 'C2' THEN 925
                ELSE 375 END
            WHERE language_score IS NULL
        """)

        await db.commit()

# Kató Agent — Build Plan

## Overview

A Telegram bot that acts as a casual native-speaking Spanish friend. It texts the user in Spanish, sends and receives voice notes, places real outbound phone calls, and nudges proactively — like a friend, not a tutor. Built solo in Python.

**Two separate channels, one shared brain:**
- **Telegram channel** — text + voice note ping-pong
- **Telnyx/phone channel** — real outbound phone calls via custom STT→LLM→TTS pipeline

Both share the same per-user memory, CEFR level, and Gemini brain.

---

## Final Tech Stack

| Layer | Choice | Why |
|---|---|---|
| Messaging | Telegram Bot API (`python-telegram-bot`) | Free, proactive outbound, voice note support |
| LLM (conversation) | Gemini 2.5 Flash | Cheapest capable model with free tier |
| LLM (summarization / CEFR) | Gemini 3.5 Flash | Better reasoning for low-frequency tasks |
| LLM fallback | Groq Llama 4 | Near-free, strong Spanish |
| STT (Telegram voice notes) | Groq Whisper Large v3 Turbo | Fastest + cheapest for async transcription |
| STT (live calls, streaming) | Deepgram Nova-3 | Built for real-time streaming STT |
| TTS (all channels) | ElevenLabs Flash v2.5 | Best Spanish voice quality; consistent persona across text and calls |
| Live call framework | Pipecat (Python) | Orchestrates STT→LLM→TTS hops; native Telnyx + ElevenLabs support |
| Live call transport | Telnyx Call Control + Media Streaming | Pure transport; we bring our own AI |
| Database | Supabase (Postgres) | Free tier; managed; easy Python client |
| Scheduler | APScheduler (in-process) | Simple; no extra infra for MVP |
| Hosting | Oracle Cloud Always Free or $5/mo VPS | 24/7 webhook + scheduler; no cold starts |
| Phone number validation | `phonenumbers` (libphonenumber) | E.164 normalization + country/timezone hints |

---

## Project Structure

```
kato-agent/
├── main.py                  # Entry point: starts webhook + scheduler
├── config.py                # Env vars, constants, model config
├── requirements.txt
├── .env
│
├── bot/
│   ├── handlers.py          # Telegram message/voice handlers
│   ├── onboarding.py        # Onboarding conversation flow (ConversationHandler)
│   └── commands.py          # /start, /stop, /status slash commands
│
├── agent/
│   ├── brain.py             # Core LLM wrapper (Gemini); builds system prompt
│   ├── persona.py           # Persona definitions and system prompt templates
│   ├── memory.py            # Read/write/summarize user memory
│   ├── cefr.py              # CEFR level assessment logic
│   └── srs.py               # Spaced repetition (SM-2) for vocab
│
├── voice/
│   ├── stt.py               # Groq Whisper transcription (async, for Telegram)
│   └── tts.py               # ElevenLabs TTS (returns OGG/Opus for Telegram)
│
├── calls/
│   ├── placer.py            # place_call(user_id): single entry point for all call triggers
│   ├── pipeline.py          # Pipecat pipeline: Deepgram → Gemini → ElevenLabs
│   ├── telnyx_handler.py    # FastAPI WebSocket handler for Telnyx media stream
│   └── context.py           # Pulls user memory + recent messages for call context injection
│
├── scheduler/
│   ├── jobs.py              # APScheduler job definitions
│   └── nudges.py            # Generates daily nudge content
│
└── db/
    ├── client.py            # Supabase client singleton
    ├── models.py            # Table schema constants
    └── queries.py           # All DB read/write helpers
```

---

## Data Model

```sql
-- Core user record
CREATE TABLE users (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  telegram_id     BIGINT UNIQUE NOT NULL,
  phone_number    TEXT,                    -- E.164 format
  target_language TEXT DEFAULT 'es',
  cefr_level      TEXT DEFAULT 'B1',       -- A1, A2, B1, B2, C1, C2
  interests       TEXT[],
  timezone        TEXT,
  preferred_nudge_time  TIME,
  preferred_call_time   TIME,
  text_consent    BOOLEAN DEFAULT TRUE,
  call_consent    BOOLEAN DEFAULT FALSE,
  persona_id      TEXT DEFAULT 'sofia',
  onboarding_complete BOOLEAN DEFAULT FALSE,
  created_at      TIMESTAMPTZ DEFAULT NOW()
);

-- Running compact memory profile per user
CREATE TABLE memory (
  user_id         UUID REFERENCES users(id) PRIMARY KEY,
  summary         TEXT,                    -- LLM-maintained compact summary
  updated_at      TIMESTAMPTZ DEFAULT NOW()
);

-- Spaced repetition vocab
CREATE TABLE vocab (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         UUID REFERENCES users(id),
  term            TEXT NOT NULL,
  translation     TEXT,
  sm2_easiness    FLOAT DEFAULT 2.5,
  sm2_interval    INT DEFAULT 1,           -- days
  sm2_repetitions INT DEFAULT 0,
  next_review_at  DATE DEFAULT CURRENT_DATE
);

-- Rolling message log (last 50 per user, pruned by scheduler)
CREATE TABLE messages (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         UUID REFERENCES users(id),
  role            TEXT NOT NULL,           -- 'user' | 'assistant'
  content         TEXT NOT NULL,
  modality        TEXT DEFAULT 'text',     -- 'text' | 'voice'
  created_at      TIMESTAMPTZ DEFAULT NOW()
);

-- Scheduled and triggered calls
CREATE TABLE scheduled_calls (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         UUID REFERENCES users(id),
  scheduled_for   TIMESTAMPTZ NOT NULL,
  status          TEXT DEFAULT 'pending',  -- 'pending' | 'dialing' | 'completed' | 'failed' | 'cancelled'
  trigger_type    TEXT NOT NULL,           -- 'scheduled' | 'user_request' | 'agent'
  telnyx_call_id  TEXT,
  created_at      TIMESTAMPTZ DEFAULT NOW()
);
```

---

## Stage 1 MVP — Telegram + Voice Notes + Nudges

**Goal:** Validate that users actually practice and come back. No live calls yet.

### Step 1: Project Scaffold

- [ ] Create `kato-agent/` repo, `requirements.txt`, `.env.example`
- [ ] Install: `python-telegram-bot[webhooks]`, `google-generativeai`, `groq`, `elevenlabs`, `supabase`, `apscheduler`, `phonenumbers`, `fastapi`, `uvicorn`, `pydub`, `python-dotenv`
- [ ] Set up Supabase project, run schema SQL, grab connection string
- [ ] Wire `config.py` to load all env vars with validation on startup
- [ ] Set up `db/client.py` Supabase singleton and `db/queries.py` stubs

### Step 2: Telegram Bot Skeleton

- [ ] Register bot with BotFather, get token
- [ ] Set up webhook with FastAPI (`POST /webhook`) and `python-telegram-bot` Application
- [ ] Register `/start` command handler → triggers onboarding flow
- [ ] Confirm bot receives and echoes messages end-to-end

### Step 3: Onboarding Flow

Use `ConversationHandler` with states. Bot stays in-character as the persona throughout.

**States:**
1. `INTRO` — persona introduces itself, asks what language the user wants to practice
2. `LEVEL` — short placement chat (3-4 message exchange); bot assesses CEFR from responses
3. `INTERESTS` — "¿De qué te gusta hablar? (música, fútbol, trabajo, viajes...)"
4. `TIMEZONE` — ask or infer from phone number later
5. `NUDGE_TIME` — "¿A qué hora te mando un mensaje? ¿Mañana, tarde, noche?"
6. `PHONE` — collect phone number, validate E.164, derive country; explain it's for calls
7. `CALL_CONSENT` — separate toggle: "¿Te puedo llamar de vez en cuando?"
8. `DONE` — save user record, set `onboarding_complete = true`, send first message

**Rules:**
- Never break character during onboarding
- Gentle corrections even in onboarding messages
- If the user writes in English, reply in Spanish but scaffold appropriately for their level

### Step 4: LLM Brain

`agent/brain.py` — `get_response(user_id, user_message, modality)`:

1. Fetch user record (level, interests, persona_id) from DB
2. Fetch memory summary from `memory` table
3. Fetch last N messages from `messages` table as chat history
4. Build system prompt from `agent/persona.py` (see below)
5. Call Gemini 2.5 Flash with history + new message
6. Parse response for: reply text, any words to add to SRS, suggested CEFR re-assessment flag
7. Save user message + assistant reply to `messages`
8. Return reply text

**System prompt structure (`agent/persona.py`):**
```
You are [PERSONA_NAME], a [AGE]-year-old from [CITY], [COUNTRY].
You are texting [USER_NAME] to help them practice [LANGUAGE].
Their CEFR level is [LEVEL]. Adapt your vocabulary and sentence length accordingly.
Their interests: [INTERESTS].
About them: [MEMORY_SUMMARY]

Rules:
- Always write in [LANGUAGE], never switch to English unprompted
- Casual, Gen-Z register. Contractions, slang appropriate for [REGION]
- Correct gently: weave corrections into your reply naturally, never dump corrections
- Keep replies short (1-4 sentences) unless the user writes a lot
- If the user stumbles on a word, note it for spaced repetition
- Never break character or mention you are an AI
```

**Launch persona — Sofía:**
- 24 years old, from Mexico City
- Studying design, loves reggaetón, street food, and Formula 1
- Mexican Spanish register (not Iberian)

### Step 5: Voice Notes (Telegram)

**Receiving voice notes:**
- `MessageHandler(filters.VOICE)` in `bot/handlers.py`
- Download OGG file from Telegram file URL
- Transcribe with `voice/stt.py` → Groq Whisper Large v3 Turbo
- Pass transcript to `agent/brain.py` as normal text input with `modality='voice'`
- Reply as normal text (or voice note — see below)

**Sending voice notes:**
- `voice/tts.py` — `synthesize(text, user_id) → bytes (OGG/Opus)`
- Call ElevenLabs Flash v2.5 streaming API with persona's assigned voice ID
- Convert to OGG/Opus ≤1MB (use `pydub` if needed) for Telegram to render as playable voice note
- Send via `bot.send_voice(chat_id, voice_bytes)`

**When to send voice vs text reply:**
- If user sent a voice note → reply with voice note
- Otherwise → text reply (keep it simple for MVP; add smart switching later)

### Step 6: Proactive Nudges

`scheduler/jobs.py` — APScheduler job running every minute, checking for users whose `preferred_nudge_time` matches current time in their timezone:

```python
def nudge_job():
    users = db.get_users_due_for_nudge()
    for user in users:
        text = nudges.generate_nudge(user)
        bot.send_message(user.telegram_id, text)
        db.record_nudge_sent(user.id)
```

`scheduler/nudges.py` — calls Gemini 2.5 Flash with the persona prompt to generate a fresh, in-character nudge. Vary the format: question, observation, mini story hook, meme reference, etc.

**Streak tracking:** increment `nudge_streak` on each user-reply-within-24h; surface streak in nudge messages.

### Step 7: Memory + CEFR

**Memory summarization** (runs after every 20 messages):
- Call Gemini 3.5 Flash with last 20 messages + existing summary
- Prompt: "Update this user's memory profile. Extract interests, life details, recurring topics, words they struggle with. Keep it under 200 words."
- Overwrite `memory.summary`

**CEFR re-assessment** (runs weekly or when flagged by brain):
- Call Gemini 3.5 Flash with last 50 messages
- Prompt: "Assess this user's Spanish CEFR level (A1-C2) based on their writing. Give only the level code and a one-line reason."
- Update `users.cefr_level` if level changed

**Spaced repetition** (`agent/srs.py`):
- SM-2 algorithm implementation
- Brain flags stumble words in response; `srs.py` adds/updates them in `vocab` table
- Scheduler resurfaces due words by injecting them into brain context: "Work these words into your reply naturally: [words]"

### Step 8: Stage 1 Testing Checklist

- [ ] Onboarding flows end-to-end for a new user
- [ ] Text message → Spanish reply with correct CEFR difficulty
- [ ] Voice note → transcript → Spanish text reply
- [ ] Voice note → transcript → voice note reply
- [ ] Persona stays in character; corrections are woven in
- [ ] Memory summary updates after 20 messages
- [ ] CEFR level re-assessment runs correctly
- [ ] Daily nudge fires at the right time in user's timezone
- [ ] Streak increments and resets correctly
- [ ] SRS words surface in replies

---

## Stage 2 — Live Outbound Phone Calls

**Goal:** Add real phone calls that continue the Telegram relationship naturally.

### Architecture

```
Telnyx (places outbound call, streams audio via WebSocket)
    ↕ RTP audio (bidirectional)
Pipecat pipeline (FastAPI WebSocket endpoint):
    User audio → Deepgram Nova-3 (streaming STT)
                → Gemini 2.5 Flash (LLM, seeded with user context)
                → ElevenLabs Flash v2.5 (streaming TTS)
    → Telnyx (audio back to user's phone)
```

### Step 1: Telnyx Setup

- [ ] Create Telnyx account, add $20 credit
- [ ] Buy a phone number (US)
- [ ] Create a Call Control Application, set webhook URL to `POST /telnyx/events`
- [ ] Enable Media Streaming on the application (bidirectional RTP WebSocket)
- [ ] Note: use bare Call Control + Media Streaming — do NOT use Telnyx's AI Agent product

### Step 2: `place_call(user_id)` — Single Entry Point

`calls/placer.py`:
1. Check `users.call_consent` — abort if false
2. Check user's `preferred_call_time` window — abort if outside window (unless user-requested)
3. Pull context from `calls/context.py`:
   - Last 20 Telegram messages
   - `memory.summary`
   - `users.cefr_level`, `users.interests`
   - Any vocab due for SRS review
4. Store context in Redis or in-memory dict keyed by `call_id` (set before dial)
5. POST to Telnyx `POST /v2/calls` with user's `phone_number` and webhook URL
6. Insert row in `scheduled_calls` with `status='dialing'`

### Step 3: Telnyx Event Handler

`calls/telnyx_handler.py` — FastAPI endpoints:

- `POST /telnyx/events` — handles Telnyx webhook events:
  - `call.initiated` → acknowledge
  - `call.answered` → start Pipecat pipeline for this call, start media stream
  - `call.hangup` → tear down pipeline, update `scheduled_calls.status='completed'`, save call transcript to `messages`
- `WebSocket /telnyx/media/{call_id}` — bidirectional audio stream → feeds Pipecat pipeline

### Step 4: Pipecat Pipeline

`calls/pipeline.py` — build and run a Pipecat `Pipeline` per call:

```python
pipeline = Pipeline([
    TelnyxInputTransport(websocket),   # receives RTP audio from Telnyx
    DeepgramSTTService(                 # streaming transcription
        api_key=DEEPGRAM_KEY,
        language="es",
        model="nova-3"
    ),
    GeminiLLMService(                   # conversation turns
        api_key=GEMINI_KEY,
        model="gemini-2.5-flash",
        system_prompt=build_call_prompt(user_context)
    ),
    ElevenLabsTTSService(               # streaming synthesis
        api_key=ELEVENLABS_KEY,
        voice_id=SOFIA_VOICE_ID,
        model="eleven_flash_v2_5"
    ),
    TelnyxOutputTransport(websocket),  # sends audio back to Telnyx
])
await pipeline.run()
```

**Call system prompt** (`calls/context.py`):
- Same persona as text channel
- Includes memory summary and recent Telegram messages ("You and [USER] have been texting. Here's what you've talked about recently...")
- CEFR level → speech pace and vocabulary instructions
- Speak naturally, use filler words ("eh", "bueno", "o sea"), don't over-correct in calls

### Step 5: Three Call Trigger Paths

All call `place_call(user_id)`:

1. **Scheduled** — APScheduler checks `scheduled_calls` table every minute, fires `place_call` for rows where `scheduled_for <= now` and `status='pending'`
2. **User-requested** — intent detection in `bot/handlers.py`: if message contains call-request intent ("llámame", "call me", "podemos hablar", etc.), call `place_call(user_id)` immediately
3. **Agent-initiated** — brain can return a `suggest_call: true` flag in its response; bot sends "¿Te llamo ahora? [Sí / No]" with inline keyboard; if Sí → `place_call(user_id)`

### Step 6: Post-Call

- Deepgram provides full transcript; save to `messages` table with `modality='call'`
- Trigger memory summarization update
- Update `scheduled_calls.status = 'completed'`
- Send Telegram follow-up message in-character: "Oye, fue genial hablar contigo ☎️ [brief callback to something from the call]"

### Step 7: Stage 2 Testing Checklist

- [ ] `place_call` dials and Telnyx connects to the WebSocket
- [ ] Deepgram transcribes Spanish in real time
- [ ] Gemini responds with correct persona and CEFR-appropriate language
- [ ] ElevenLabs audio streams back to the caller with no gaps
- [ ] Hangup tears down pipeline cleanly
- [ ] Call transcript saved to messages table
- [ ] Memory update triggered post-call
- [ ] Telegram follow-up message sends after call
- [ ] Scheduled trigger fires correctly
- [ ] User-request trigger ("llámame") fires correctly
- [ ] Agent-initiated trigger shows inline keyboard and fires on Sí

---

## Stage 3 — Monetization + Scale

- Gate live-call minutes behind paid plan (e.g. 10 min/mo free, unlimited on $10/mo plan)
- Add ElevenLabs premium voice clone as a premium tier option
- Move off Gemini free tier to paid Gemini Flash-Lite for predictable quotas
- Add Stripe for subscription billing
- Add Prometheus + Grafana (or Supabase dashboard) for usage metrics

---

## Stage 4 — Expansion

- **Portuguese:** swap persona and language config; architecture is already language-agnostic
- **iMessage:** integrate via Sendblue or Blooio (~$100+/mo); calls still via Telnyx regardless
- **WhatsApp:** for LATAM users; adds paid template-message costs for nudges
- **Voice persona variety:** regional accents (Rioplatense, Iberian) as selectable options

---

## Environment Variables

```bash
# Telegram
TELEGRAM_BOT_TOKEN=

# Google Gemini
GEMINI_API_KEY=

# Groq (STT + LLM fallback)
GROQ_API_KEY=

# ElevenLabs
ELEVENLABS_API_KEY=
ELEVENLABS_SOFIA_VOICE_ID=

# Deepgram (live call STT)
DEEPGRAM_API_KEY=

# Telnyx
TELNYX_API_KEY=
TELNYX_PHONE_NUMBER=
TELNYX_PUBLIC_KEY=          # for webhook signature verification

# Supabase
SUPABASE_URL=
SUPABASE_SERVICE_KEY=

# App
WEBHOOK_BASE_URL=            # public URL of your server (for Telegram + Telnyx webhooks)
ENVIRONMENT=development      # or production
```

---

## Rough Build Timeline (Solo)

| Stage | Estimated Time |
|---|---|
| Stage 1: Scaffold + DB + bot skeleton | 1-2 days |
| Stage 1: Onboarding flow | 1-2 days |
| Stage 1: LLM brain + persona | 1-2 days |
| Stage 1: Voice notes (STT + TTS) | 1 day |
| Stage 1: Nudges + scheduler | 1 day |
| Stage 1: Memory + CEFR + SRS | 1-2 days |
| **Stage 1 total** | **~1-2 weeks** |
| Stage 2: Telnyx setup + event handler | 1 day |
| Stage 2: Pipecat pipeline | 2-3 days |
| Stage 2: Three trigger paths | 1 day |
| Stage 2: Post-call flow | 1 day |
| **Stage 2 total** | **~1 week** |

---

## Cost Reference (Per Active User / Month)

| Component | Text-only | With 20 min calls |
|---|---|---|
| Gemini 2.5 Flash | ~$0.03 | ~$0.03 |
| Groq Whisper (Telegram STT) | ~$0.002 | ~$0.002 |
| ElevenLabs (Telegram TTS) | ~$0.15 | ~$0.15 |
| Telnyx (call transport) | — | ~$0.14 |
| Deepgram (call STT) | — | ~$0.12 |
| ElevenLabs (call TTS) | — | ~$0.38 |
| **Total** | **~$0.18** | **~$0.80** |
| Hosting (flat) | $0-5/mo | $0-5/mo |

Break-even at $10/mo plan: ~13 active users.

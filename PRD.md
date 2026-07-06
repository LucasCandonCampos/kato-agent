# PRD: AI Language Conversation Partner ("Foreign Friend")

## 1. Overview

An AI agent that lives inside a messaging app and acts like a native-speaking friend abroad who helps the user practice a language. It texts the user in the target language, sends and receives voice messages, and can hold real spoken phone calls. It nudges the user proactively (daily texts, scheduled calls), tracks their proficiency, and scales difficulty to their level.

**Target user:** people who already have some proficiency in a language (not absolute beginners) and want a low-pressure native-speaking partner to practice speaking with, since speaking is the hardest skill to practice alone.

**Positioning:** not a "tutor" or a "lesson app." A friend. The product feel is a relationship, not an exercise. No corporate tone, no lesson-plan UI, no worksheet energy.

**First language:** Spanish. Second: Portuguese. The architecture is language-agnostic; Spanish is just the launch config.

**Core differentiator:** every competitor (Langua, Speak, TalkPal, etc.) lives in its own dedicated app the user has to open. This product lives in a channel the user already uses all day and reaches out *to them*, unprompted, like a real friend. The wedge is channel + persona + habit loop, not model quality.

## 2. Goals and non-goals

### Goals
- Deliver a messaging-native agent (text + voice notes) that feels like a real casual native speaker.
- Support real, live spoken phone calls with full context from the text relationship.
- Proactively nudge users and schedule calls to drive consistent speaking practice.
- Track each user's proficiency (CEFR A1-C2) and adapt difficulty automatically.
- Ship an MVP cheaply and fast, solo, in Python.

### Non-goals (for MVP)
- iMessage / "blue text" delivery (documented as a later migration; see §9).
- A native mobile app or web app of our own.
- Structured curriculum, grammar drills, or lesson tracks.
- Multi-language at launch (Spanish only; Portuguese is a fast-follow via config).
- In-chat live voice calls via Telegram's native VoIP (not possible for bots; see §7).

## 3. Core concept / how it works

1. **Onboarding (in Telegram):** the bot introduces itself as a persona (a specific native-speaker character), captures the user's target language, current level, interests, timezone, phone number, and consent for text nudges and call nudges (separately).
2. **Daily relationship (text + voice notes):** the agent texts the user in the target language, sends voice notes, and responds to the user's text or voice replies. It corrects gently and in-character, not like a red-pen teacher. It nudges proactively at the user's preferred time ("¡Oye! ¿Listo para practicar 5 min?").
3. **Live calls:** on a schedule the user set, or when the user says "call me," or when the agent decides a conversation should escalate to voice, the backend places a real outbound phone call. The call opens with full context from the recent text conversation and the user's level, and runs as a natural spoken conversation.
4. **Progress and adaptation:** the agent maintains a running memory of the user (level, interests, struggle words) and periodically re-assesses their CEFR level from conversation, adjusting vocabulary complexity, sentence length, speech pace, and how much scaffolding it gives.

## 4. Tech stack

Chosen for cheapest/fastest solo build in Python. Every component has a free or near-free tier at MVP scale.

| Layer | Choice | Notes |
|---|---|---|
| Messaging channel | **Telegram Bot API** | Free. Sends/receives text + voice notes. Free unlimited proactive outbound messages (critical for nudges). Python: `python-telegram-bot`. |
| LLM "brain" | **Google Gemini 2.5 Flash** (primary), **Groq-hosted Llama** (low-latency fallback) | Gemini Flash has a genuine free tier and is natively multimodal (can take audio directly). Groq for cheapest/fastest turns. Persona and pedagogy live in the system prompt. |
| Speech-to-text | **Groq Whisper Large v3 Turbo** | ~$0.04/hr, ~217x realtime, strong Spanish, free tier covers MVP. |
| Text-to-speech | **Cartesia Sonic** or **OpenAI gpt-4o-mini-tts** (default); **ElevenLabs** (optional premium voice) | Cartesia is cheap + low-latency + conversational. ElevenLabs sounds most human but ~5x cost; gate as premium later. |
| Live call telephony | **Telnyx Voice API + Media Streaming** (Call Control, bring-your-own-AI) | Pure transport. ~$0.002/min base + ~$0.005/min SIP ≈ ~$0.007/min. NOT Telnyx's bundled AI Agent product — we bring our own AI. |
| Live call AI | **OpenAI Realtime API** or **Gemini Live** (speech-to-speech), bridged over the Telnyx media WebSocket | Our backend owns the bridge; Telnyx just moves audio. Alternatively self-host a Pipecat pipeline (Groq STT + LLM + Cartesia TTS) later. |
| Database | **Supabase (Postgres, free tier)** or SQLite for v0 | Stores user profile, level, memory summary, vocab/SRS, schedules, consent. |
| Scheduler | **APScheduler** in-process, or a cron job | Fires daily nudges and scheduled calls. |
| Hosting | **Oracle Cloud Always Free** or a **$5/mo VPS** | Runs the bot 24/7 (webhook + scheduler). Avoids serverless cold starts. |
| Phone number validation | **`phonenumbers`** (Python, libphonenumber) | Normalize to E.164, derive country/timezone hints. |

## 5. Features

### 5.1 Onboarding
- Bot introduces itself in-character as a named native-speaker persona.
- Captures: target language (Spanish for MVP), self-reported level + a short placement chat, interests/topics, timezone, preferred nudge time, preferred call time(s), phone number, and **separate consent toggles for text nudges and call nudges**.
- Phone number normalized to E.164 via `phonenumbers`; reject invalid input; derive country.
- Optional (post-MVP): SMS/call OTP to verify number ownership before scheduling recurring calls.
- Sets expectation clearly that the number will be used for scheduled/triggered calls.

### 5.2 Text conversation
- Agent texts in the target language, in a casual, Gen-Z, easy-going register defined by the system prompt.
- Handles user text replies with in-character, gentle correction (never a correction dump; weave it into the reply).
- Difficulty (vocabulary, sentence length, amount of L1 scaffolding) scales to the stored CEFR level.

### 5.3 Voice notes
- Agent sends voice notes (TTS) via Telegram `sendVoice` (OGG/Opus, ≤1MB to render as a playable voice note).
- User can reply with voice notes; backend downloads the file, transcribes via Groq Whisper, and processes as normal input.
- Voice register matches the persona (casual, human).

### 5.4 Live phone calls
- **Trigger paths (all call one `place_call(user_id)` function):**
  1. Scheduled — scheduler checks a `scheduled_calls` table and fires at the set time.
  2. User-requested — user texts "call me" (or equivalent intent) in Telegram.
  3. Agent-initiated — the agent decides mid-conversation to escalate to voice.
- **Context injection:** before dialing, `place_call()` pulls the user's recent Telegram messages + running memory summary + CEFR level from the DB and seeds the call's realtime-model system prompt, so the call continues the relationship naturally.
- **Flow:** backend calls Telnyx `POST /v2/calls` → Telnyx dials the user's real phone → on answer, Telnyx forks live audio to our WebSocket (`stream_bidirectional_mode: rtp`) → our backend bridges to OpenAI Realtime / Gemini Live → audio streamed back over the same socket.
- Calls respect the user's call-consent toggle and preferred call window; users can opt out of call nudges while keeping text nudges.

### 5.5 Proactive nudges / accountability
- Daily proactive text (and optionally voice note) at the user's preferred time, generated in-character.
- Streak / consistency tracking.
- Ability to schedule a call as an accountability mechanism ("¿Te llamo mañana a las 6?").
- All proactive messaging is free on Telegram (no template-message restriction like WhatsApp).

### 5.6 Progress tracking and adaptation
- Store CEFR level (A1-C2) per user; run a short placement chat at onboarding and periodically (e.g. weekly) re-assess from recent transcripts.
- Maintain a compact running **memory summary** per user (interests, recurring struggles, life details) rather than full transcripts, to keep token costs low.
- **Spaced repetition (SM-2)** for words the user stumbles on; resurface them in future texts, voice notes, and calls.
- Feed level + memory into every system prompt so difficulty adapts automatically.

## 6. Data model (minimum)

`users`: `telegram_id`, `phone_number` (E.164), `target_language`, `cefr_level`, `interests`, `timezone`, `preferred_nudge_time`, `preferred_call_time`, `text_consent` (bool), `call_consent` (bool), `persona_id`, `created_at`.

`memory`: `user_id`, `summary` (running compact profile), `updated_at`.

`vocab`: `user_id`, `term`, `sm2_easiness`, `sm2_interval`, `sm2_repetitions`, `next_review_at`.

`messages` (optional / rolling window): `user_id`, `role`, `content`, `modality` (text/voice), `created_at`.

`scheduled_calls`: `user_id`, `scheduled_for`, `status`, `trigger_type` (scheduled/user/agent).

## 7. Key technical constraints / gotchas

- **Telegram bots cannot make or receive native VoIP calls.** Live calls must go over real telephony (Telnyx) to the user's phone number, or a Telegram Mini App + WebRTC (heavier; not chosen for MVP). This is why we collect a phone number.
- **Two separate systems sharing one AI backend.** There is a "text/voice-note channel" (Telegram) and a "call channel" (Telnyx → phone). They are not unified; they share the same LLM/voice brain and the same per-user memory. Design for this split from day one.
- **Use Telnyx bare Call Control + Media Streaming, not the bundled AI Agent product.** We bring our own AI; Telnyx is pure transport. Telnyx publishes a Python/FastAPI tutorial doing exactly this pattern (outbound call → Media Streaming → OpenAI Realtime bridge) — use it as the template.
- **Outbound calling consent matters.** US outbound-call consent rules are stricter than for texting. Capture explicit call consent at onboarding; keep it separate from text consent.
- **Free tiers move fast.** Gemini free quotas were recently cut and are not available to end users in the EEA/UK/Switzerland (those need the paid tier). Re-verify pricing/limits before launch.
- **Latency:** voice-note ping-pong is turn-based and fine (~2-4s). Live calls need a realtime speech-to-speech model or a tuned pipeline for sub-1s feel; co-locating via Telnyx helps.

## 8. Rough economics (per active user / month)

Assume ~150 texts, ~30 voice notes received (~3 min audio), ~30 TTS replies (~3k chars), ~20 min live call.

- Telegram messaging: $0.
- LLM (Gemini Flash): free tier likely covers it; else cents.
- STT (Groq, 3 min): ~$0.002.
- TTS (Cartesia/OpenAI, ~3k chars): ~$0.04-0.10 (ElevenLabs ~$0.30).
- Live call telephony (Telnyx, 20 min): ~$0.14.
- Live call AI (Realtime, 20 min): ~$0.40-0.75.
- Hosting: $0-6/mo flat (not per user).

**Turn-based only:** well under $0.20/user/mo + flat hosting. **With 20 min live call:** ~$0.60-1.00/user/mo. Costs scale mainly on (a) live-call minutes and (b) premium TTS — the two things to gate behind a paid plan.

## 9. Roadmap / staged build

- **Stage 1 (MVP):** Telegram + Gemini Flash + Groq Whisper + cheap TTS + voice-note ping-pong + Supabase + APScheduler nudges. Validate that users actually practice and retain.
- **Stage 2:** Add live outbound calls via Telnyx Call Control + Media Streaming bridged to OpenAI Realtime / Gemini Live, with chat-context injection and the three trigger paths.
- **Stage 3:** When free tiers run out (dozens of DAUs), move to paid Gemini Flash-Lite + Groq paid tier. Add premium ElevenLabs voice and gate live-call minutes behind a paid plan.
- **Stage 4:** Add Portuguese via config. Optionally add iMessage as a premium channel via a managed provider (Sendblue/Blooio), accepting $100+/mo and platform risk — note iMessage has no live-call API, so calls stay on Telnyx regardless of messaging channel. Optionally add WhatsApp for regions that live there (accepting paid template-message costs for nudges).

## 10. Open questions

- Which persona(s) to launch with, and how much slang/register variation per region (Mexican vs. Iberian vs. Rioplatense Spanish)?
- Default TTS voice: Cartesia vs. OpenAI for the free tier — needs a listening test in Spanish.
- Realtime call model: OpenAI Realtime vs. Gemini Live — needs a latency + Spanish-quality bake-off.
- How aggressive should proactive nudging be by default, and what are the opt-out / frequency controls?
- Number verification (OTP) at onboarding: MVP or fast-follow?

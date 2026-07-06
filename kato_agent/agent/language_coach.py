"""
Silent background language quality analysis.
Called as asyncio.create_task() from handlers — never blocks the response path.
"""
import asyncio
import json
import logging
from typing import Optional

import anthropic
import config
from db import queries

logger = logging.getLogger(__name__)

_client: anthropic.AsyncAnthropic | None = None


def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=config.CLAUDE_API_KEY)
    return _client


# Human-readable labels for each error type (used in struggle memory items)
_STRUGGLE_DESC = {
    "gender_agreement":    "gender agreement (el/la confusion)",
    "ser_estar":           "ser vs. estar",
    "preterite_imperfect": "preterite vs. imperfect",
    "subjunctive_missing": "subjunctive mood",
    "word_order":          "word order (English structure in Spanish)",
    "false_cognate":       "false cognates",
    "vocab_choice":        "vocabulary choice",
    "missing_accent":      "accent marks",
    "verb_conjugation":    "verb conjugation",
    "article_usage":       "article usage",
    "pronunciation":       "pronunciation clarity",
}

_CEFR_THRESHOLDS = [
    (150, "A1"), (300, "A2"), (500, "B1"), (650, "B2"), (850, "C1"), (1001, "C2"),
]


def score_to_cefr(score: int) -> str:
    for threshold, level in _CEFR_THRESHOLDS:
        if score < threshold:
            return level
    return "C2"


async def _analyze_with_haiku(text: str, user: dict) -> Optional[dict]:
    """Call Claude Haiku to detect grammar/vocab errors. Returns parsed JSON or None."""
    level = user.get("cefr_level", "B1")
    score = user.get("language_score") or 375

    prompt = (
        f"You are a silent Spanish language coach. Analyze this learner's message.\n"
        f"Level: {level} ({score}/1000)\n"
        f'Message: "{text}"\n\n'
        f"Identify ALL grammar, vocabulary, word order, and structural errors.\n"
        f"Return ONLY valid JSON — no commentary, no markdown fences:\n"
        f'{{\n'
        f'  "score_delta": <int -10 to +10>,\n'
        f'  "grammar_score": <0-100 or null if <4 words>,\n'
        f'  "vocab_score": <0-100 or null if <4 words>,\n'
        f'  "errors": [\n'
        f'    {{"type": "gender_agreement", "error_text": "la problema",\n'
        f'      "correction": "el problema", "explanation": "problema is masculine",\n'
        f'      "severity": "minor"}}\n'
        f'  ]\n'
        f'}}\n\n'
        f"severity: minor=small slip, moderate=changes meaning, major=completely wrong\n"
        f"score_delta: +3 base for any Spanish attempt, then subtract per error severity\n"
        f"If the message is English only or under 4 words, return: "
        f'{{"score_delta": 0, "grammar_score": null, "vocab_score": null, "errors": []}}'
    )

    try:
        resp = await _get_client().messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=500,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = (resp.content[0].text or "").strip()
        # Strip markdown code fences if model adds them
        if raw.startswith("```"):
            parts = raw.split("```")
            raw = parts[1].lstrip("json").strip() if len(parts) > 1 else raw
        return json.loads(raw)
    except Exception as e:
        logger.error(f"[language_coach] Haiku analysis failed: {e}")
        return None


async def _apply_delta(user_id: str, delta: int) -> None:
    """Apply score delta with daily ±50 cap, clamped to [0, 1000]."""
    user = await queries.get_user_by_id(user_id)
    if not user:
        return

    current = user.get("language_score") or 375
    clamped = max(-10, min(10, delta))

    today_sum = await queries.get_todays_score_delta_sum(user_id)
    if today_sum >= 50 and clamped > 0:
        clamped = 0
    elif today_sum <= -50 and clamped < 0:
        clamped = 0

    new_score = max(0, min(1000, current + clamped))
    await queries.update_language_score(user_id, new_score)


async def _sync_struggle_memory(user_id: str) -> None:
    """Upsert struggle memory items for error types with ≥3 occurrences in 30 days."""
    try:
        recent = await queries.get_recent_error_types(user_id, days=30)
        active_content: set[str] = set()

        for error_type, count in recent:
            if count >= 3:
                desc = _STRUGGLE_DESC.get(error_type, error_type.replace("_", " "))
                content = f"struggles with {desc}"
                active_content.add(content)
                await queries.upsert_memory_item(user_id, "struggle", content)

        await queries.cleanup_stale_struggles(user_id, active_content)
    except Exception as e:
        logger.error(f"[language_coach] struggle sync failed for {user_id}: {e}")


async def analyze_text(user_id: str, text: str, modality: str = "text") -> None:
    """
    Silently analyze a text message for grammar and vocabulary quality.
    Fire-and-forget — all errors are swallowed at the top level.
    """
    try:
        words = text.split()
        if len(words) < 4:
            return

        user = await queries.get_user_by_id(user_id)
        if not user:
            return

        result = await _analyze_with_haiku(text, user)
        if not result:
            return

        delta = result.get("score_delta", 0)
        errors = result.get("errors") or []

        analysis_id = await queries.save_language_analysis(
            user_id=user_id,
            modality=modality,
            raw_input=text,
            word_count=len(words),
            error_count=len(errors),
            score_delta=delta,
            grammar_score=result.get("grammar_score"),
            vocab_score=result.get("vocab_score"),
            pronunciation_score=None,
        )

        if errors:
            await queries.save_language_errors(analysis_id, user_id, errors)

        await _apply_delta(user_id, delta)
        await _sync_struggle_memory(user_id)

        logger.info(
            f"[language_coach] text {user_id[:8]}: delta={delta}, errors={len(errors)}"
        )
    except Exception as e:
        logger.error(f"[language_coach] analyze_text failed for {user_id}: {e}")


async def analyze_audio(
    user_id: str,
    audio_bytes: bytes,
    transcript: str,
    modality: str = "voice",
    source_format: str = "ogg",
) -> None:
    """
    Silently analyze audio for pronunciation + transcript for grammar.
    Fire-and-forget.

    source_format: "ogg" (Telegram voice notes) or "wav16k" (call turns, already WAV 16kHz).
    """
    try:
        words = (transcript or "").split()
        if len(words) < 3:
            return

        user = await queries.get_user_by_id(user_id)
        if not user:
            return

        from voice.pronunciation import assess_pronunciation

        # Text + pronunciation analysis in parallel
        text_task = asyncio.create_task(_analyze_with_haiku(transcript, user))
        pron_task = asyncio.create_task(
            assess_pronunciation(audio_bytes, transcript, source_format)
        )
        text_result, pron_result = await asyncio.gather(
            text_task, pron_task, return_exceptions=True
        )

        if isinstance(text_result, Exception):
            logger.error(f"[language_coach] text analysis error: {text_result}")
            text_result = None
        if isinstance(pron_result, Exception):
            logger.error(f"[language_coach] pronunciation error: {pron_result}")
            pron_result = None

        delta = text_result.get("score_delta", 0) if text_result else 0
        errors = list(text_result.get("errors") or []) if text_result else []

        pronunciation_score = None
        if pron_result and isinstance(pron_result, dict):
            pronunciation_score = pron_result.get("pronunciation_score")
            acc = pron_result.get("accuracy_score", 100)
            if acc < 60:
                worst = sorted(
                    pron_result.get("word_scores", []),
                    key=lambda w: w.get("accuracy", 100),
                )[:3]
                worst_words = ", ".join(
                    w["word"] for w in worst if w.get("accuracy", 100) < 60
                )
                errors.append({
                    "type": "pronunciation",
                    "error_text": worst_words or transcript[:60],
                    "correction": "(needs clearer pronunciation)",
                    "explanation": f"Azure accuracy: {acc:.0f}/100",
                    "severity": "minor" if acc >= 45 else "moderate",
                })
                delta = max(-10, delta - 1)

        analysis_id = await queries.save_language_analysis(
            user_id=user_id,
            modality=modality,
            raw_input=transcript,
            word_count=len(words),
            error_count=len(errors),
            score_delta=delta,
            grammar_score=text_result.get("grammar_score") if text_result else None,
            vocab_score=text_result.get("vocab_score") if text_result else None,
            pronunciation_score=pronunciation_score,
        )

        if errors:
            await queries.save_language_errors(analysis_id, user_id, errors)

        await _apply_delta(user_id, delta)
        await _sync_struggle_memory(user_id)

        logger.info(
            f"[language_coach] {modality} {user_id[:8]}: "
            f"delta={delta}, errors={len(errors)}, pron={pronunciation_score}"
        )
    except Exception as e:
        logger.error(f"[language_coach] analyze_audio failed for {user_id}: {e}")

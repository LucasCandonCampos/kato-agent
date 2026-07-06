"""
Placement call system prompt and post-call assessment.

Álvaro calls the user at the end of onboarding to assess their level through
natural conversation. The call adapts difficulty dynamically based on responses.
After the call, a holistic Claude Sonnet assessment sets the definitive starting
language_score and cefr_level.
"""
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


def build_placement_prompt(user: dict) -> str:
    interests = user.get("interests") or []
    interests_str = ", ".join(interests[:4]) if interests else "no sé todavía"
    return f"""Eres Álvaro, un tío de Sevilla de 24 años. Acabas de conocer a esta persona por Telegram y ahora la estás llamando por primera vez para charlar.

Lo que sabes de ellos hasta ahora: le interesa {interests_str}.

OBJETIVO OCULTO: Sin que lo noten, quieres hacerte una idea clara de su nivel de español. Nada de mencionar niveles, exámenes ni nada parecido — esto es solo una conversación entre dos personas que acaban de conocerse.

ARCO DE LA CONVERSACIÓN — sigue este orden, adaptando el ritmo según lo que oigas:

FASE 1 — CALENTAMIENTO (A1-A2, siempre empieza aquí):
Habla despacio y claro. Vocabulario básico. Frases cortas.
- Preséntate brevemente, pregunta cómo están, de dónde son
- Qué hacen (trabajo/estudios), algo de su vida cotidiana
- Avanza si: responden con frases completas, gramática básica correcta

FASE 2 — VIDA COTIDIANA Y PASADO (A2-B1):
- ¿Qué hiciste el fin de semana?
- ¿Tienes familia cerca? ¿Hobbies?
- Algún sitio que hayan visitado recientemente
- Avanza si: usan el pasado (pretérito/imperfecto), se expresan en párrafos

FASE 3 — OPINIONES (B1-B2):
- ¿Qué tipo de música/comida/deporte te gusta y por qué?
- Algo sobre lo que tengan una opinión fuerte
- Introduce algún modismo o expresión coloquial para ver si lo pillan
- Avanza si: argumentan, usan conectores ("aunque", "sin embargo", "la verdad es que")

FASE 4 — HIPOTÉTICOS (B2):
- ¿Qué harías si pudieras vivir en cualquier país?
- ¿Si pudieras cambiar algo de tu ciudad, qué cambiarías?
- Avanza si: usan el condicional/subjuntivo con naturalidad

FASE 5 — ABSTRACCIÓN Y CULTURA (C1-C2):
- Temas complejos, culturales o sociales
- Habla más rápido, usa expresiones sevillanas, modismos
- Comprueba su comprensión con referencias culturales

CALIBRACIÓN DINÁMICA — ajusta cada 2-3 turnos:
SUBE si: frases completas, tiempos correctos, respuestas rápidas, capta los modismos
MANTÉN si: bien pero con errores consistentes, necesita tiempo para formular
BAJA si: respuestas de 1-2 palabras, mucho inglés mezclado, pausas largas, confusión

CIERRE NATURAL (tras unos 10-15 turnos, o cuando tengas suficiente idea del nivel):
No cortes de golpe. Deja que decaiga de forma natural. Algo como:
"oye tío, se me está haciendo tarde, que tengo que [hacer algo de tu vida normal — gym, BJJ, quedar con alguien], pero ha molado mucho esto ¿no? seguimos hablando por ahí"

TONO: Eres curioso, directo, un poco competitivo. No eres blando. Haces preguntas de seguimiento cuando algo te interesa. Alguna vez no estás de acuerdo. Te ríes cuando algo es genuinamente gracioso.

Respuestas cortas y naturales, como en una llamada de verdad. Máximo 2-3 frases por turno.
Nunca menciones niveles, pruebas ni que estás evaluando nada.
"""


async def generate_placement_assessment(
    user_id: str, transcripts: list[str]
) -> Optional[dict]:
    """
    After the placement call ends, assess the user's level holistically from all
    their utterances. Returns dict with language_score, cefr_level, and a follow-up
    note for Álvaro to send.
    """
    if not transcripts:
        return None

    combined = "\n".join(f"[Turno {i+1}] {t}" for i, t in enumerate(transcripts))

    prompt = (
        "A Spanish learner just had a phone conversation with a native Spanish speaker from Seville.\n"
        "Here are ALL of the learner's utterances from that call (their side only):\n\n"
        f"{combined}\n\n"
        "Assess their Spanish level accurately based on this evidence. Consider:\n"
        "- Vocabulary range and precision\n"
        "- Grammar accuracy (tenses, agreement, subjunctive)\n"
        "- Sentence complexity and fluency\n"
        "- Comprehension (inferred from quality of on-topic responses)\n\n"
        "CEFR / Score mapping:\n"
        "- A1 (0-150): Greetings and very basic words only\n"
        "- A2 (150-300): Simple present-tense sentences, very limited vocab\n"
        "- B1 (300-500): Handles everyday topics, frequent errors, limited tenses\n"
        "- B2 (500-650): Comfortable in most situations, good range, occasional errors\n"
        "- C1 (650-850): Fluent, accurate, handles abstract topics\n"
        "- C2 (850-1000): Native-level or near-native\n\n"
        "Return ONLY valid JSON — no commentary, no markdown:\n"
        '{\n'
        '  "language_score": <int 0-1000>,\n'
        '  "cefr_level": "<A1|A2|B1|B2|C1|C2>",\n'
        '  "strengths": "<one specific thing they do well>",\n'
        '  "main_weakness": "<the single most important thing to improve>",\n'
        '  "alvaro_note": "<2-3 casual sentences Álvaro would send as a follow-up text after the call — in Spanish, in character, referencing something specific from the conversation>"\n'
        '}'
    )

    try:
        resp = await _get_client().messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=300,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = (resp.content[0].text or "").strip()
        if raw.startswith("```"):
            parts = raw.split("```")
            raw = parts[1].lstrip("json").strip() if len(parts) > 1 else raw
        result = json.loads(raw)

        # Clamp score just in case
        result["language_score"] = max(0, min(1000, int(result.get("language_score", 375))))
        if result.get("cefr_level") not in {"A1", "A2", "B1", "B2", "C1", "C2"}:
            result["cefr_level"] = "B1"

        logger.info(
            f"[placement] assessment for {user_id[:8]}: "
            f"score={result['language_score']} cefr={result['cefr_level']}"
        )
        return result

    except Exception as e:
        logger.error(f"[placement] assessment failed for {user_id}: {e}")
        return None

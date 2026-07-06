"""
Álvaro's daily life event engine.
- mundane/minor tiers: random template selection (no API call)
- moderate/significant/major tiers: Claude generation with arc awareness
- Significant+ events sync into memory_items
- Arc system tracks ongoing storylines (romance, work, health, personal)
"""

import json
import random
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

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

SPAIN_TZ = ZoneInfo("Europe/Madrid")

def get_spain_date() -> str:
    return datetime.now(SPAIN_TZ).strftime("%Y-%m-%d")

def get_spain_now() -> datetime:
    return datetime.now(SPAIN_TZ)


# ── Tier weights ──────────────────────────────────────────────────────────────

TIER_WEIGHTS = {
    "mundane":     60,
    "minor":       25,
    "moderate":    10,
    "significant":  4,
    "major":        1,
}

def _roll_tier() -> str:
    population = list(TIER_WEIGHTS.keys())
    weights = list(TIER_WEIGHTS.values())
    return random.choices(population, weights=weights, k=1)[0]


# ── Templates (mundane + minor — no API call) ─────────────────────────────────

MUNDANE_TEMPLATES = [
    ("work",       "Día normal en Macco, sin noticias.",               "El sprint va según lo previsto. Nada del otro mundo, pero el equipo está bien."),
    ("work",       "Reunión larga en Macco que podría haber sido un correo.", "Una hora y media hablando de arquitectura de sistemas. Productive pero agotador."),
    ("gym",        "Fue al gimnasio después del trabajo.",              "Piernas. Nada más que contar."),
    ("gym",        "Entreno de empuje en el gimnasio.",                 "Banca y press militar. Regular tirando a bien."),
    ("bjj",        "Clase de BJJ en Roger Gracie.",                    "Lo sometieron tres veces. Normal para un blanco de dos meses. La técnica va mejorando, aunque no se nota."),
    ("bjj",        "Sparring duro en Roger Gracie.",                   "Rodó con un azul que le dio una paliza educada. Aprendió más en veinte minutos que en toda la semana."),
    ("betis",      "Betis empató fuera de casa.",                      "Un punto. Rafa está cabreado, como siempre que no se gana. Álvaro lo ve más tranquilo."),
    ("betis",      "Entrenamiento abierto del Betis, poco más.",        "Noticias del club pero sin sustancia. El mercado de invierno se acerca y todos tienen una teoría."),
    ("friends",    "Quedó con Rafa a tomar algo por Triana.",          "Dos cañas, mucho hablar de Betis, nada en concreto. El plan perfecto para un martes."),
    ("friends",    "Comida rápida con Paco en el curro.",              "Bocadillo de jamón en el bar de abajo. Paco se quejó de un cliente. Álvaro escuchó."),
    ("going_out",  "Se quedó en casa después del trabajo.",            "Serie, cena, cama antes de las doce. Que conste que puede hacer esto."),
    ("personal",   "Día tranquilo, nada especial.",                    "Trabajo, gym, casa. El tipo de día que luego no recuerdas pero que necesitas."),
    ("personal",   "Escuchó el nuevo de Quevedo en el metro.",         "Tres canciones en repeat. Tiene opiniones sobre el álbum pero no se las ha dicho a nadie todavía."),
    ("family",     "Cenó en casa de sus padres.",                      "Tortilla de su madre, conversación normal, Javi provocando con algún comentario sobre el Sevilla. Rutina."),
    ("family",     "Carmencita le mandó tres memes seguidos.",         "No tiene ni idea de por qué su hermana de 15 años está despierta a las 2am. No preguntó."),
]

MINOR_TEMPLATES = [
    ("gym",     "Marcó un PR en peso muerto.",                        "Llevaba semanas intentándolo. No se lo dijo a nadie en voz alta pero está bastante contento consigo mismo."),
    ("gym",     "Consiguió las cinco series en banca por primera vez.", "El peso que llevaba semanas bloqueándole. Pequeña victoria pero real."),
    ("bjj",     "Por primera vez sometió a alguien en BJJ.",           "Era un tío nuevo, vale, pero cuenta. Rafa no va a entender por qué esto es importante. Nadie que no haga BJJ lo entiende."),
    ("bjj",     "Le salió la guardia araña por fin.",                  "Lleva un mes intentando usarla en sparring sin que funcione. Hoy funcionó. Dos segundos, pero funcionó."),
    ("work",    "Cerró un bug que llevaba tres días persiguiendo.",    "Era algo tonto al final, como suele pasar. Pero la satisfacción de encontrarlo no tiene precio."),
    ("work",    "Le tocó arreglar un bug en producción a las 7pm.",   "No era grave pero tardó más de la cuenta. Llegó tarde al gym. Mala suerte."),
    ("betis",   "Betis ganó, tres a uno.",                            "Rafa le mandó un audio de dos minutos gritando. Bien merecido. Buena noche."),
    ("betis",   "Fichaje del Betis que nadie esperaba.",              "El club anunció una incorporación interesante. Álvaro tiene sus reservas pero le gusta la dirección."),
    ("friends", "Noche improvisada con Carlos y Rafa.",               "Carlos propuso algo de última hora. Acabaron en un bar nuevo por Alfalfa que no estaba mal. Volvió a casa a las dos."),
    ("friends", "Rodrigo le pasó un corto que merece la pena.",       "Película de unos veinte minutos de un director iraní. Mejor de lo que esperaba. Se lo va a decir a Ale."),
    ("family",  "Javi le mandó un audio burlándose del Betis.",       "El Sevilla ganó un partido de pretemporada intrascendente y Javi ya está en modo celebración. Álvaro no respondió. Estrategia."),
    ("family",  "Ale le recomendó una película.",                     "Según ella, es imprescindible. Según él, tiene doscientas pendientes. Pero se la apuntó."),
    ("going_out","Noche en Antique con el grupo.",                    "Buena música, buen ambiente. Llegó a casa a las cinco. Mañana va a costar pero mereció la pena."),
    ("personal", "Encontró un sitio nuevo para desayunar cerca del curro.", "El café no era tan bueno como en El Comercio, pero la tostada estaba bien. Le va a dar una segunda oportunidad."),
    ("personal", "Se le acabó el cable del cargador.",                "El cuarto en menos de un año. Esta vez lo tiró él mismo antes de que se rompiera del todo. Progreso."),
]


def _pick_template(templates: list) -> tuple[str, str, str]:
    return random.choice(templates)


# ── Claude generation (moderate / significant / major) ────────────────────────

GENERATION_PROMPT = """You are generating a daily life event for Álvaro Gómez Navarro, 24, software engineer at Macco Robotics in Sevilla. Die-hard Betis fan. Goes to the gym. Does BJJ (white belt). Goes out in Sevilla (Antique, Gran Vía, Uthopia). Friends: Rafa, Carlos, Iban, Armando, Jose Juan, Rodrigo. Siblings: Ale (23, journalism/cinema), Javi (21, architecture student, Sevilla FC fan), Carmencita (15). Parents: Miguel (oncologist), Marta (nurse).

You must generate a tier={tier} event. Guidelines per tier:
- moderate: noteworthy but not life-changing. First date. Conflict at work. Big night out. Javi drama. Something that will come up in conversation.
- significant: real impact on his life. Promotion talks. Starting to date someone. Family health scare. Betis derbi result. Something that lingers for days.
- major: life-changing. Layoff or promotion confirmed. Breakup. Big family event. Something that reshapes his current situation.

Active story arcs (ongoing storylines — your event should acknowledge or develop these if relevant):
{arcs}

Recent events (last 7 days, for continuity — don't repeat exact events):
{recent}

Return ONLY valid JSON, no explanation:
{{
  "tier": "{tier}",
  "category": "<work|bjj|gym|family|friends|betis|romance|going_out|personal>",
  "summary": "<1 sentence, what happened today>",
  "detail": "<2-4 sentences with texture — how he feels, what it means, what came of it>",
  "arc_action": <null | {{"type": "start_arc", "arc_type": "<romance|work|health|personal>", "title": "<short title>", "detail": "<2-3 sentences of background>"}} | {{"type": "resolve_arc", "arc_id": "<id>"}}>
}}"""


async def _generate_with_claude(
    tier: str,
    active_arcs: list[dict],
    recent_events: list[dict],
) -> dict:
    arcs_str = "\n".join(f"- [{a['id']}] {a['title']}: {a['detail']}" for a in active_arcs) or "None"
    recent_str = "\n".join(f"- {e['event_date']} ({e['tier']}): {e['summary']}" for e in recent_events) or "None"

    response = await _get_client().messages.create(
        model=config.CLAUDE_MODEL,
        max_tokens=512,
        temperature=1.0,
        messages=[{
            "role": "user",
            "content": GENERATION_PROMPT.format(
                tier=tier,
                arcs=arcs_str,
                recent=recent_str,
            ),
        }],
    )
    raw = response.content[0].text.strip() if response.content else ""
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    return json.loads(raw)


# ── Arc management ────────────────────────────────────────────────────────────

async def _handle_arc_action(user_id: str, arc_action: dict | None, event_id: str) -> str | None:
    """Process arc_action from Claude. Returns arc_id if one was started or continued."""
    if not arc_action:
        return None

    action_type = arc_action.get("type")

    if action_type == "start_arc":
        # Don't exceed 2 active arcs
        active = await queries.get_active_arcs(user_id)
        if len(active) >= 2:
            return None
        arc = await queries.save_life_arc(
            user_id=user_id,
            arc_type=arc_action.get("arc_type", "personal"),
            title=arc_action.get("title", ""),
            detail=arc_action.get("detail", ""),
        )
        return arc["id"]

    if action_type == "resolve_arc":
        arc_id = arc_action.get("arc_id")
        if arc_id:
            await queries.resolve_life_arc(arc_id)
    return None


# ── Memory sync ───────────────────────────────────────────────────────────────

async def _sync_to_memory(user_id: str, tier: str, category: str, detail: str) -> None:
    """Write significant+ events into memory_items so Álvaro never forgets them."""
    if tier == "significant":
        await queries.upsert_memory_item(user_id, "episode", detail)
    elif tier == "major":
        await queries.upsert_memory_item(user_id, "episode", detail)
        # Romance breakups become grudges; work events become facts
        if category == "romance":
            await queries.upsert_memory_item(user_id, "grudge", detail)
        elif category == "work":
            await queries.upsert_memory_item(user_id, "fact", detail)


# ── Public entry point ────────────────────────────────────────────────────────

async def generate_daily_event(user_id: str) -> dict | None:
    """
    Generate today's life event for a user. Idempotent — safe to call multiple times.
    Returns the event dict, or None on failure.
    """
    today = get_spain_date()

    # Don't regenerate if today's event already exists
    existing = await queries.get_todays_event(user_id, today)
    if existing:
        return existing

    tier = _roll_tier()

    try:
        if tier in ("mundane", "minor"):
            templates = MUNDANE_TEMPLATES if tier == "mundane" else MINOR_TEMPLATES
            category, summary, detail = _pick_template(templates)
            arc_id = None
        else:
            active_arcs = await queries.get_active_arcs(user_id)
            recent_events = await queries.get_recent_events(user_id, days=7)
            data = await _generate_with_claude(tier, active_arcs, recent_events)
            category = data.get("category", "personal")
            summary = data.get("summary", "")
            detail = data.get("detail", "")
            arc_id = await _handle_arc_action(user_id, data.get("arc_action"), "")

        event = await queries.save_life_event(
            user_id=user_id,
            event_date=today,
            tier=tier,
            category=category,
            summary=summary,
            detail=detail,
            arc_id=arc_id,
        )

        if tier in ("significant", "major"):
            await _sync_to_memory(user_id, tier, category, detail)

        logger.info(f"Life event generated for {user_id}: [{tier}] {summary}")
        return event

    except Exception as e:
        logger.error(f"Failed to generate life event for {user_id}: {e}")
        return None

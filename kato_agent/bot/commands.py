from telegram import Update
from telegram.ext import ContextTypes
from db import queries

_CEFR_LABEL = {
    "A1": "principiante",
    "A2": "básico",
    "B1": "intermedio",
    "B2": "intermedio-alto",
    "C1": "avanzado",
    "C2": "casi nativo",
}

_ERROR_LABEL = {
    "gender_agreement":    "género (el/la)",
    "ser_estar":           "ser vs. estar",
    "preterite_imperfect": "pasado (indefinido/imperfecto)",
    "subjunctive_missing": "subjuntivo",
    "word_order":          "orden de palabras",
    "false_cognate":       "falsos amigos",
    "vocab_choice":        "vocabulario",
    "missing_accent":      "tildes/acentos",
    "verb_conjugation":    "conjugación verbal",
    "article_usage":       "artículos",
    "pronunciation":       "pronunciación",
}


async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await queries.get_user_by_telegram_id(update.effective_user.id)
    if user:
        await queries.update_user(user["id"], text_consent=False, call_consent=False)
    await update.message.reply_text(
        "Okey, te quito de mi lista 😔 Si quieres volver a practicar, solo manda /start."
    )


async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await queries.get_user_by_telegram_id(update.effective_user.id)
    if not user:
        await update.message.reply_text("No hay nada que borrar todavía.")
        return
    await queries.clear_history(user["id"])
    await update.message.reply_text("Limpio. Empezamos de cero 🧹")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await queries.get_user_by_telegram_id(update.effective_user.id)
    if not user or not user.get("onboarding_complete"):
        await update.message.reply_text("Todavía no terminamos de conocernos. Manda /start para empezar.")
        return

    vocab = await queries.get_due_vocab(user["id"], limit=100)
    streak = user.get("nudge_streak", 0)
    level = user.get("cefr_level", "B1")

    await update.message.reply_text(
        f"📊 *Tu progreso*\n\n"
        f"Nivel: *{level}*\n"
        f"Racha: *{streak} días* 🔥\n"
        f"Palabras en repaso: *{len(vocab)}*",
        parse_mode="Markdown",
    )


async def cmd_score(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await queries.get_user_by_telegram_id(update.effective_user.id)
    if not user or not user.get("onboarding_complete"):
        await update.message.reply_text("primero preséntate, manda /start")
        return

    score = user.get("language_score") or 375
    level = user.get("cefr_level", "B1")
    label = _CEFR_LABEL.get(level, level)

    stats = await queries.get_language_stats(user["id"], days=7)
    errors = await queries.get_recent_error_types(user["id"], days=30)

    total = stats.get("total_analyses") or 0
    days_active = stats.get("days_active") or 0
    delta = stats.get("total_score_delta") or 0
    delta_str = f"+{delta}" if delta >= 0 else str(delta)

    lines = [f"puntuación: {score}/1000 ({level} - {label})"]
    lines.append(f"esta semana: {total} interacciones, activo {days_active}/7 días ({delta_str} puntos)")

    if errors:
        top = errors[:3]
        err_lines = [f"  {_ERROR_LABEL.get(e, e)} ({n}x)" for e, n in top]
        lines.append("fallos frecuentes:\n" + "\n".join(err_lines))
    else:
        lines.append("sin errores registrados todavía")

    await update.message.reply_text("\n\n".join(lines))


async def cmd_reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await queries.get_user_by_telegram_id(update.effective_user.id)
    if not user:
        await update.message.reply_text("no hay nada que borrar")
        return

    await queries.reset_user(user["id"])
    await update.message.reply_text(
        "listo. borré todo lo que sé de ti.\n\nmanda /start para volver a empezar desde cero."
    )

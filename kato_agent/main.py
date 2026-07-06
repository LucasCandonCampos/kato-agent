"""
Kató Agent — entry point.

Polling mode  (local dev): WEBHOOK_BASE_URL is empty → python-telegram-bot handles everything
Webhook mode  (production): WEBHOOK_BASE_URL is set   → FastAPI serves /webhook + /health
"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request, Response, WebSocket
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters

import config
from db.client import init_db
from bot.onboarding import build_onboarding_handler
from bot.handlers import handle_text, handle_voice
from bot.commands import cmd_stop, cmd_status, cmd_clear, cmd_score, cmd_reset
from scheduler.jobs import init_scheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def _error_handler(update: object, context) -> None:
    logger.error("Unhandled exception", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text(
            "Uy, algo salió mal de mi lado 😅 Inténtalo de nuevo."
        )


def _build_app() -> Application:
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()
    app.add_handler(build_onboarding_handler())
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("clear", cmd_clear))
    app.add_handler(CommandHandler("score", cmd_score))
    app.add_handler(CommandHandler("reset", cmd_reset))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(_error_handler)
    return app


# ── Polling mode (local dev) ──────────────────────────────────────────────────

async def _polling_main() -> None:
    await init_db()
    os.makedirs(config.AUDIO_TEMP_DIR, exist_ok=True)

    tg_app = _build_app()
    init_scheduler(tg_app.bot)

    logger.info("Kató Agent starting in POLLING mode.")
    async with tg_app:
        await tg_app.start()
        await tg_app.updater.start_polling(drop_pending_updates=True)
        logger.info("Polling started. Press Ctrl+C to stop.")
        await asyncio.Event().wait()  # run forever


# ── Webhook mode (production) ─────────────────────────────────────────────────

tg_app: Application | None = None


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    global tg_app
    await init_db()
    os.makedirs(config.AUDIO_TEMP_DIR, exist_ok=True)

    if not config.TELEGRAM_WEBHOOK_SECRET:
        raise RuntimeError(
            "TELEGRAM_WEBHOOK_SECRET must be set before running in webhook mode."
        )

    tg_app = _build_app()
    await tg_app.initialize()
    await tg_app.start()
    await tg_app.bot.set_webhook(
        url=f"{config.WEBHOOK_BASE_URL}/webhook",
        secret_token=config.TELEGRAM_WEBHOOK_SECRET,
    )
    init_scheduler(tg_app.bot)

    logger.info(f"Kató Agent starting in WEBHOOK mode → {config.WEBHOOK_BASE_URL}/webhook")
    yield

    await tg_app.updater.stop()
    await tg_app.stop()
    await tg_app.shutdown()
    logger.info("Kató Agent stopped.")


api = FastAPI(lifespan=lifespan)


@api.get("/health")
async def health():
    return {"status": "ok"}


@api.post("/webhook")
async def telegram_webhook(request: Request) -> Response:
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token")
    if secret != config.TELEGRAM_WEBHOOK_SECRET:
        return Response(status_code=403)
    data = await request.json()
    update = Update.de_json(data, tg_app.bot)
    await tg_app.process_update(update)
    return Response(status_code=200)


# ── Twilio Programmable Voice ─────────────────────────────────────────────────

@api.post("/twilio/twiml/{user_id}")
async def twilio_twiml(user_id: str, request: Request) -> Response:
    """
    Twilio fetches this when the call is answered.
    Returns TwiML that opens a bidirectional Media Stream to our WebSocket.
    """
    from calls.twilio_client import validate_signature

    form = await request.form()
    url = f"{config.WEBHOOK_BASE_URL}/twilio/twiml/{user_id}"
    signature = request.headers.get("X-Twilio-Signature", "")
    if not validate_signature(url, dict(form), signature):
        return Response(status_code=403)

    ws_url = config.WEBHOOK_BASE_URL.replace("https://", "wss://") + "/twilio/media"
    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect>
    <Stream url="{ws_url}" />
  </Connect>
</Response>"""
    return Response(content=twiml, media_type="application/xml")


@api.websocket("/twilio/media")
async def twilio_media_ws(ws: WebSocket) -> None:
    """Bidirectional audio WebSocket for Twilio Media Streams."""
    from calls.media_bridge import handle_media_stream
    await handle_media_stream(ws)


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if config.WEBHOOK_BASE_URL:
        uvicorn.run(
            "main:api",
            host="0.0.0.0",
            port=int(os.getenv("PORT", 8000)),
            reload=config.ENVIRONMENT == "development",
        )
    else:
        try:
            asyncio.run(_polling_main())
        except KeyboardInterrupt:
            logger.info("Stopped.")

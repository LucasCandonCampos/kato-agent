import os
from dotenv import load_dotenv

load_dotenv()

def _require(key: str) -> str:
    val = os.getenv(key)
    if not val:
        raise RuntimeError(f"Missing required env var: {key}")
    return val

# Telegram
TELEGRAM_BOT_TOKEN = _require("TELEGRAM_BOT_TOKEN")
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")

# Only these Telegram user IDs may use the bot. Comma-separated, e.g. "123456789,987654321".
# Empty means nobody is authorized (fail closed) — set this before running.
ALLOWED_TELEGRAM_IDS = {
    int(x) for x in os.getenv("ALLOWED_TELEGRAM_IDS", "").split(",") if x.strip()
}

# Anthropic Claude
CLAUDE_API_KEY = _require("CLAUDE_API_KEY")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-haiku-4-5-20251001")

# Groq
GROQ_API_KEY = _require("GROQ_API_KEY")

# ElevenLabs
ELEVENLABS_API_KEY = _require("ELEVENLABS_API_KEY")
ELEVENLABS_SOFIA_VOICE_ID = _require("ELEVENLABS_SOFIA_VOICE_ID")

# Database
DB_PATH = os.getenv("DB_PATH", "kato.db")

# App
WEBHOOK_BASE_URL = os.getenv("WEBHOOK_BASE_URL", "")
ENVIRONMENT = os.getenv("ENVIRONMENT", "development")

# Twilio (calling)
TWILIO_ACCOUNT_SID  = os.getenv("TWILIO_ACCOUNT_SID", "")    # ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_AUTH_TOKEN   = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_PHONE_NUMBER = os.getenv("TWILIO_PHONE_NUMBER", "")    # E.164, e.g. +12025551234

# Azure Cognitive Services (pronunciation assessment — F0 free tier: 5h/month)
AZURE_SPEECH_KEY = os.getenv("AZURE_SPEECH_KEY", "")
AZURE_SPEECH_REGION = os.getenv("AZURE_SPEECH_REGION", "")

AUDIO_TEMP_DIR = "/tmp/kato_audio"
MESSAGE_HISTORY_LIMIT = 12
MEMORY_UPDATE_INTERVAL = 20  # messages between memory summarizations
MESSAGE_PRUNE_KEEP = 50

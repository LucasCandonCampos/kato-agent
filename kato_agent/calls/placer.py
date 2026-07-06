"""Place outbound calls via Twilio Programmable Voice."""
import logging
from db import queries
import config

logger = logging.getLogger(__name__)


async def place_call(
    user_id: str,
    trigger_type: str = "user_request",
    call_type: str = "regular",
) -> None:
    """Initiate an outbound call to the user. No-ops if Twilio is not configured."""
    if not config.TWILIO_ACCOUNT_SID or not config.TWILIO_AUTH_TOKEN or not config.TWILIO_PHONE_NUMBER:
        logger.warning("Twilio not configured — set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_PHONE_NUMBER")
        return

    if not config.WEBHOOK_BASE_URL:
        logger.warning("WEBHOOK_BASE_URL not set — Twilio cannot reach our TwiML endpoint in polling mode")
        return

    user = await queries.get_user_by_id(user_id)
    if not user or not user.get("phone_number"):
        logger.warning(f"No phone number stored for user {user_id}")
        return

    from calls.twilio_client import dial
    from calls.media_bridge import register_pending

    twiml_url = f"{config.WEBHOOK_BASE_URL}/twilio/twiml/{user_id}"

    try:
        call_sid = await dial(user["phone_number"], twiml_url)
        register_pending(call_sid, user_id, call_type=call_type)
        logger.info(f"Call placed: user={user_id[:8]} call_sid={call_sid} type={call_type}")
    except Exception as e:
        logger.error(f"Failed to place call for {user_id}: {e}")

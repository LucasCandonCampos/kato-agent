"""Twilio Programmable Voice REST client — place outbound calls."""
import base64
import hashlib
import hmac
import logging
import httpx
import config

logger = logging.getLogger(__name__)
_BASE = "https://api.twilio.com/2010-04-01"


def validate_signature(url: str, params: dict, signature: str) -> bool:
    """Verify X-Twilio-Signature per Twilio's request validation algorithm."""
    if not signature or not config.TWILIO_AUTH_TOKEN:
        return False
    s = url + "".join(f"{k}{v}" for k, v in sorted(params.items()))
    mac = hmac.new(config.TWILIO_AUTH_TOKEN.encode(), s.encode(), hashlib.sha1)
    expected = base64.b64encode(mac.digest()).decode()
    return hmac.compare_digest(expected, signature)


def _auth() -> tuple[str, str]:
    return (config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)


async def dial(to_number: str, twiml_url: str) -> str:
    """Place an outbound call. Returns call SID."""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(
            f"{_BASE}/Accounts/{config.TWILIO_ACCOUNT_SID}/Calls.json",
            auth=_auth(),
            data={
                "To": to_number,
                "From": config.TWILIO_PHONE_NUMBER,
                "Url": twiml_url,   # Twilio fetches TwiML here on answer
                "Method": "POST",
            },
        )
        resp.raise_for_status()
        sid = resp.json()["sid"]
        logger.info(f"Twilio call placed → SID {sid}")
        return sid


async def hangup(call_sid: str) -> None:
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            await client.post(
                f"{_BASE}/Accounts/{config.TWILIO_ACCOUNT_SID}/Calls/{call_sid}.json",
                auth=_auth(),
                data={"Status": "completed"},
            )
        except Exception as e:
            logger.warning(f"hangup failed for {call_sid}: {e}")

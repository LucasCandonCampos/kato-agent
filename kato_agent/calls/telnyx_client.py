"""Telnyx Call Control REST API — place calls, start streaming, hangup."""
import base64
import logging
import httpx
import config

logger = logging.getLogger(__name__)
_BASE = "https://api.telnyx.com/v2"


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {config.TELNYX_API_KEY}",
        "Content-Type": "application/json",
    }


async def dial(user_id: str, to_number: str, webhook_url: str) -> str:
    """Place an outbound call. Returns call_control_id."""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(
            f"{_BASE}/calls",
            headers=_headers(),
            json={
                "to": to_number,
                "from": config.TELNYX_PHONE_NUMBER,
                "connection_id": config.TELNYX_CONNECTION_ID,
                "webhook_url": webhook_url,
                "webhook_url_method": "POST",
                # Encode user_id so we can recover it on call.answered
                "client_state": base64.b64encode(user_id.encode()).decode(),
            },
        )
        resp.raise_for_status()
        data = resp.json()["data"]
        return data["call_control_id"]


async def stream_start(call_control_id: str, stream_ws_url: str) -> None:
    """Start bidirectional RTP media streaming on an answered call."""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(
            f"{_BASE}/calls/{call_control_id}/actions/streaming_start",
            headers=_headers(),
            json={
                "stream_url": stream_ws_url,
                "stream_bidirectional_mode": "rtp",
                "stream_bidirectional_codec": "PCMU",
            },
        )
        resp.raise_for_status()


async def hangup(call_control_id: str) -> None:
    """Hang up an active call."""
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            await client.post(
                f"{_BASE}/calls/{call_control_id}/actions/hangup",
                headers=_headers(),
            )
        except Exception as e:
            logger.warning(f"hangup failed for {call_control_id}: {e}")

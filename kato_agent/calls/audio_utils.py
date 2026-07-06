"""μ-law (PCMU G.711) ↔ PCM utilities for telephony audio."""
import io
import wave
import numpy as np

# Pre-compute the μ-law decode table (256 entries, ITU-T G.711)
_ULAW_TABLE = np.zeros(256, dtype=np.int16)
for _i in range(256):
    _b = ~_i & 0xFF
    _sign = (_b & 0x80)
    _exp = (_b >> 4) & 0x07
    _mantissa = _b & 0x0F
    _linear = ((_mantissa << 1) + 33) << _exp
    _linear -= 33
    _ULAW_TABLE[_i] = -_linear if _sign else _linear


def ulaw_to_linear16(ulaw_bytes: bytes) -> np.ndarray:
    """Decode PCMU μ-law bytes → int16 PCM samples at 8kHz."""
    indices = np.frombuffer(ulaw_bytes, dtype=np.uint8)
    return _ULAW_TABLE[indices]


def ulaw_to_wav(ulaw_bytes: bytes, source_rate: int = 8000, target_rate: int = 16000) -> bytes:
    """Convert PCMU μ-law 8kHz → WAV PCM16 at target_rate (simple integer upsampling)."""
    linear = ulaw_to_linear16(ulaw_bytes)
    ratio = target_rate // source_rate
    upsampled = np.repeat(linear, ratio) if ratio > 1 else linear
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(target_rate)
        wf.writeframes(upsampled.tobytes())
    return buf.getvalue()


def rms_energy(ulaw_bytes: bytes) -> float:
    """RMS energy of a PCMU frame — used by VAD."""
    if not ulaw_bytes:
        return 0.0
    linear = ulaw_to_linear16(ulaw_bytes).astype(np.float32)
    return float(np.sqrt(np.mean(linear ** 2)))


# G.711 exponent lookup — maps (biased_magnitude >> 7) to exponent segment
_EXP_LUT = np.array([
    0, 0, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3, 3, 3,
    4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4,
    5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5,
    5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5,
    6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6,
    6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6,
    6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6,
    6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
], dtype=np.int32)


def pcm16_to_ulaw8(pcm_bytes: bytes, source_rate: int = 16000, target_rate: int = 8000) -> bytes:
    """
    Downsample 16-bit linear PCM and encode to 8-bit G.711 μ-law (ITU-T compatible).
    Vectorized — matches audioop.lin2ulaw output.
    """
    BIAS = 132   # 0x84
    CLIP = 32635

    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.int32)
    step = source_rate // target_rate
    if step > 1:
        samples = samples[::step]

    # Positive samples: sign flag 0x80; negative: 0x00 (G.711 convention — inverted from intuition)
    sign = np.where(samples >= 0, np.int32(0x80), np.int32(0))
    # Biased magnitude, symmetric for ±
    pcm = np.where(samples >= 0, samples + BIAS, BIAS - samples)
    pcm = np.clip(pcm, 0, CLIP)

    exp = _EXP_LUT[(pcm >> 7) & 0xFF]
    mantissa = (pcm >> (exp + 3)) & 0x0F
    ulaw = (~(sign | (exp << 4) | mantissa)) & 0xFF
    return ulaw.astype(np.uint8).tobytes()

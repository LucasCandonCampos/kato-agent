"""Azure Cognitive Services pronunciation assessment for Spanish audio."""
import asyncio
import io
import json
import logging
import wave
from typing import Optional

import config

logger = logging.getLogger(__name__)


def _wav_to_pcm(wav_bytes: bytes) -> bytes:
    """Extract raw PCM frames from WAV bytes (handles any header size)."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        return wf.readframes(wf.getnframes())


def _ogg_to_wav_16k(ogg_bytes: bytes) -> bytes:
    """Convert OGG (Telegram voice note) → 16kHz 16-bit mono WAV."""
    from pydub import AudioSegment
    seg = AudioSegment.from_ogg(io.BytesIO(ogg_bytes))
    seg = seg.set_frame_rate(16000).set_channels(1).set_sample_width(2)
    buf = io.BytesIO()
    seg.export(buf, format="wav")
    return buf.getvalue()


def _assess_sync(pcm_bytes: bytes, transcript: str) -> dict:
    """Blocking Azure SDK call — called via asyncio.to_thread()."""
    import azure.cognitiveservices.speech as speechsdk

    speech_config = speechsdk.SpeechConfig(
        subscription=config.AZURE_SPEECH_KEY,
        region=config.AZURE_SPEECH_REGION,
    )
    speech_config.speech_recognition_language = "es-ES"

    pron_config = speechsdk.PronunciationAssessmentConfig(
        reference_text=transcript,
        grading_system=speechsdk.PronunciationAssessmentGradingSystem.HundredMark,
        granularity=speechsdk.PronunciationAssessmentGranularity.Phoneme,
    )
    pron_config.enable_prosody_assessment()

    audio_format = speechsdk.audio.AudioStreamFormat(
        samples_per_second=16000,
        bits_per_sample=16,
        channels=1,
    )
    stream = speechsdk.audio.PushAudioInputStream(stream_format=audio_format)
    audio_config = speechsdk.audio.AudioConfig(stream=stream)

    recognizer = speechsdk.SpeechRecognizer(
        speech_config=speech_config,
        audio_config=audio_config,
    )
    pron_config.apply_to(recognizer)

    stream.write(pcm_bytes)
    stream.close()

    result = recognizer.recognize_once()
    pron_result = speechsdk.PronunciationAssessmentResult(result)

    if not pron_result or pron_result.accuracy_score is None:
        return {}

    # Word-level scores from the JSON response property
    word_scores = []
    try:
        raw_json = result.properties.get(
            speechsdk.PropertyId.SpeechServiceResponse_JsonResult, "{}"
        )
        details = json.loads(raw_json)
        for w in details.get("NBest", [{}])[0].get("Words", []):
            pron = w.get("PronunciationAssessment", {})
            if pron:
                word_scores.append({
                    "word": w.get("Word", ""),
                    "accuracy": pron.get("AccuracyScore", 0),
                })
    except Exception:
        pass

    acc = pron_result.accuracy_score or 0
    flu = pron_result.fluency_score or 0
    com = pron_result.completeness_score or 0
    pro = pron_result.prosody_score or 0

    return {
        "accuracy_score": acc,
        "fluency_score": flu,
        "completeness_score": com,
        "prosody_score": pro,
        "pronunciation_score": round(0.4 * acc + 0.3 * flu + 0.2 * com + 0.1 * pro, 1),
        "word_scores": word_scores,
    }


async def assess_pronunciation(
    audio_bytes: bytes,
    transcript: str,
    source_format: str = "ogg",
) -> Optional[dict]:
    """
    Assess Spanish pronunciation using Azure Cognitive Services.

    source_format: "ogg" for Telegram voice notes, "wav16k" for call turns
                   (already 16kHz WAV from ulaw_to_wav).
    Returns scores dict or None on failure / missing config.
    """
    if not config.AZURE_SPEECH_KEY or not config.AZURE_SPEECH_REGION:
        logger.debug("Azure Speech not configured — skipping pronunciation assessment")
        return None

    if not transcript or len(transcript.split()) < 3:
        return None

    try:
        if source_format == "ogg":
            wav_bytes = await asyncio.to_thread(_ogg_to_wav_16k, audio_bytes)
        else:
            wav_bytes = audio_bytes  # already 16kHz WAV from ulaw_to_wav()

        pcm_bytes = await asyncio.to_thread(_wav_to_pcm, wav_bytes)
        result = await asyncio.to_thread(_assess_sync, pcm_bytes, transcript)
        return result if result else None

    except Exception as e:
        logger.error(f"[pronunciation] Azure assessment failed: {e}")
        return None

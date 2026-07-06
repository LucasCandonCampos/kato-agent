"""
Energy-based two-tier Voice Activity Detector for telephony (20ms PCMU frames).

Two-tier end-of-utterance detection:
  FIRST_SILENCE_FRAMES (~400ms): emits "candidate" — maybe done, run semantic check
  FIRST + EXTRA (~1000ms total): emits "done" — definitely done, fire regardless

This allows the semantic check in media_bridge to confirm a complete thought early
(~600ms total) while making mid-sentence thinking pauses (~1s needed) much harder
to false-positive on.
"""
from calls.audio_utils import rms_energy

SILENCE_THRESHOLD    = 150   # RMS energy below this = silence
FIRST_SILENCE_FRAMES = 20    # ~400ms → emit "candidate"
EXTRA_SILENCE_FRAMES = 30    # ~600ms more → emit "done" (1000ms total silence)
MIN_SPEECH_FRAMES    = 5     # ignore clips shorter than ~100ms


class SilenceDetector:
    def __init__(self):
        self._reset()

    def process(self, ulaw_frame: bytes) -> tuple[str, bytes | None]:
        """
        Feed one 20ms PCMU frame.

        Returns (status, audio):
          "listening", None   — collecting, no event
          "candidate", audio  — first silence threshold hit; do semantic completeness check
          "resumed",   None   — user started speaking again after candidate; cancel check
          "done",      audio  — second threshold hit; fire the turn regardless
        """
        energy = rms_energy(ulaw_frame)
        self._buffer.extend(ulaw_frame)

        if energy > SILENCE_THRESHOLD:
            if self._state == "maybe_done":
                # User resumed mid-pause — they weren't done
                self._state = "listening"
                return "resumed", None
            self._has_speech = True
            self._speech_frames += 1
            self._silent_frames = 0

        elif self._has_speech:
            self._silent_frames += 1

            if self._state == "listening" and self._silent_frames >= FIRST_SILENCE_FRAMES:
                if self._speech_frames >= MIN_SPEECH_FRAMES:
                    self._state = "maybe_done"
                    return "candidate", bytes(self._buffer)
                else:
                    self._reset()

            elif self._state == "maybe_done":
                if self._silent_frames >= FIRST_SILENCE_FRAMES + EXTRA_SILENCE_FRAMES:
                    if self._speech_frames >= MIN_SPEECH_FRAMES:
                        data = bytes(self._buffer)
                        self._reset()
                        return "done", data
                    else:
                        self._reset()

        else:
            # Trim leading silence — keep only 40ms
            if len(self._buffer) > 320:
                self._buffer = self._buffer[-320:]

        return "listening", None

    def flush(self) -> bytes | None:
        """Flush any partial utterance (call on hangup)."""
        if self._has_speech and self._speech_frames >= MIN_SPEECH_FRAMES:
            data = bytes(self._buffer)
            self._reset()
            return data
        return None

    def _reset(self):
        self._buffer        = bytearray()
        self._has_speech    = False
        self._speech_frames = 0
        self._silent_frames = 0
        self._state         = "listening"

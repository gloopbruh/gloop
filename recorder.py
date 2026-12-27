"""Audio capture. One sink per chunk; each speaker's track is padded with silence so timestamps line up."""
import logging
import time

import discord
from discord.opus import Decoder

BYTES_PER_SEC = Decoder.SAMPLING_RATE * Decoder.SAMPLE_SIZE
MIN_GAP = BYTES_PER_SEC // 10  # gaps under 100 ms are just network jitter


def padding_needed(elapsed: float, written: int, chunk_len: int) -> int:
    """Bytes of silence to insert so this packet lands at `elapsed` seconds into the track."""
    gap = int(elapsed * BYTES_PER_SEC) - chunk_len - written
    if gap < MIN_GAP:
        return 0
    return gap - gap % Decoder.SAMPLE_SIZE


def user_id(user) -> int | None:
    if user is None:
        return None
    return getattr(user, "id", user) if not isinstance(user, int) else user


class ChunkSink(discord.sinks.WaveSink):
    """WaveSink that pads silence by wall clock and drops anyone who opted out."""

    def __init__(self, optout: set[int], on_pcm=None):
        super().__init__()
        self.started = time.monotonic()
        self.optout = optout  # shared with the session, so opt-outs apply instantly
        self.on_pcm = on_pcm  # live copy of each packet for voice chat; never touches the recording
        self._written: dict = {}

    def write(self, data, user):
        if user_id(user) in self.optout:
            return
        pcm = data.pcm if hasattr(data, "pcm") else data
        if self.on_pcm:
            try:
                self.on_pcm(user, pcm)
            except Exception:
                logging.getLogger("gloop").exception("voice chat hook")
        written = self._written.get(user, 0)
        pad = padding_needed(time.monotonic() - self.started, written, len(pcm))
        if pad:
            super().write(b"\x00" * pad, user)
        super().write(pcm, user)
        self._written[user] = written + pad + len(pcm)

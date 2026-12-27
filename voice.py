"""Ask Gloop out loud in a call: "hey Gloop, ..." -> the agent -> a typed answer in the call's text chat.

Runs next to the note recording, never instead of it: the sink hands every raw packet to on_pcm,
which splits each speaker into utterances on ~0.8s of silence. Utterances go through a small fast
Whisper model; only ones with the wake word reach the agent. Gloop never speaks; it types.
"""
import array
import asyncio
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import discord
from discord.opus import Decoder

from recorder import user_id

log = logging.getLogger("gloop-voice")

BYTES_PER_SEC = Decoder.SAMPLING_RATE * Decoder.SAMPLE_SIZE  # 48 kHz, stereo, 16-bit
SILENCE_SEC = 0.8        # this much quiet ends an utterance
MIN_SPEECH_SEC = 0.4     # shorter blips (coughs, clicks) are ignored
MAX_UTTERANCE_SEC = 20   # long monologues get cut so a question never waits forever
VOICED_LEVEL = 500       # peak int16 amplitude that counts as speech
WAKE_FOLLOWUP_SEC = 8    # "Hey Gloop" ... pause ... question: the next utterance counts

# Wake words: "hey/yo/ok Gloop" (plus how Whisper mishears it), "Gloop," at the start, ", Gloop?" at the end.
# "gloop" is not an everyday word, so it also triggers anywhere in a sentence; "glue" only with hey/yo in front.
_GLOOP = r"(?:gloop|glooop|gloup|glup|gloob|gloopy|glop)"
WAKE = re.compile(
    rf"\b(?:(?:hey|hi|hello|yo|ok|okay)[\s,]+)?{_GLOOP}\b[\s,.!?:;-]*"     # (hey) Gloop ...
    rf"|\b(?:hey|hi|hello|yo|ok|okay)[\s,]+glue\b[\s,.!?:;-]*",          # "hey glue" = Whisper mishearing
    re.I,
)


def find_wake(text: str) -> str | None:
    """None = no wake word. Otherwise the question around it ("" = they only said the wake word)."""
    m = WAKE.search(text or "")
    if not m:
        return None
    after = text[m.end():].strip(" ,.!?;:-")
    if after:
        return after
    before = text[: m.start()].strip(" ,.!?;:-")
    return before if len(before.split()) >= 2 else ""  # "what's a vtable again, Gloop?"


def level(pcm: bytes) -> int:
    """Peak amplitude of a 16-bit PCM packet (every 8th sample is plenty to tell speech from silence)."""
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return max((abs(x) for x in a[::8]), default=0)


class UtteranceSplitter:
    """Per-speaker buffers. feed() a packet, get back finished utterances [(speaker_id, pcm)].
    Thread safe: packets arrive on the voice receive thread, flush() runs on the event loop."""

    def __init__(self, silence=SILENCE_SEC, min_speech=MIN_SPEECH_SEC, max_len=MAX_UTTERANCE_SEC, voiced=VOICED_LEVEL):
        self.silence, self.voiced = silence, voiced
        self.min_bytes = int(min_speech * BYTES_PER_SEC)
        self.max_bytes = int(max_len * BYTES_PER_SEC)
        self._buf: dict = {}  # uid -> [pcm bytearray, voiced bytes, last voiced time]
        self._lock = threading.Lock()

    def feed(self, uid, pcm: bytes, now: float) -> list[tuple]:
        loud = level(pcm) >= self.voiced
        with self._lock:
            b = self._buf.get(uid)
            if b is None:
                if not loud:
                    return []
                b = self._buf[uid] = [bytearray(), 0, now]
            b[0] += pcm
            if loud:
                b[1] += len(pcm)
                b[2] = now
            if (not loud and now - b[2] >= self.silence) or len(b[0]) >= self.max_bytes:
                return self._close(uid)
        return []

    def flush(self, now: float) -> list[tuple]:
        """Discord stops sending packets when someone goes quiet, so time alone has to end those utterances."""
        out = []
        with self._lock:
            for uid in [u for u, b in self._buf.items() if now - b[2] >= self.silence]:
                out += self._close(uid)
        return out

    def _close(self, uid) -> list[tuple]:
        pcm, voiced, _ = self._buf.pop(uid)
        return [(uid, bytes(pcm))] if voiced >= self.min_bytes else []


def to_whisper(pcm: bytes):
    """48 kHz stereo int16 -> 16 kHz mono float32, what faster-whisper takes directly (no temp file)."""
    import numpy as np
    a = np.frombuffer(pcm[: len(pcm) // 4 * 4], dtype=np.int16).reshape(-1, 2).mean(axis=1)
    return (a[::3] / 32768.0).astype(np.float32)


def transcribe_utterance(model, pcm: bytes) -> str:
    segments, _ = model.transcribe(to_whisper(pcm), language="en", beam_size=1, without_timestamps=True,
                                   condition_on_previous_text=False, initial_prompt="Hey Gloop.")
    return " ".join(s.text.strip() for s in segments).strip()


# "@Gloop voice off", "@Gloop turn voice replies on"
VOICE_CMD = re.compile(r"^(?:<@!?\d+>\s*)*(?:turn\s+)?voice(?:\s+replies)?\s+(on|off)[.!]?$", re.I)


class VoiceChat:
    """One per listener. start(session) when a call is recorded, stop() when it ends."""

    def __init__(self, settings, agent, bot):
        self.s, self.agent, self.bot = settings, agent, bot
        self.exec = ThreadPoolExecutor(max_workers=1)  # separate from the notes transcriber
        self.model = None
        self.session = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.splitter = UtteranceSplitter()
        self.heard: asyncio.Queue | None = None
        self.tasks: list[asyncio.Task] = []
        self.waiting: dict = {}        # uid -> time they said just "hey Gloop"
        self.history: list[dict] = []  # recent Q&A in this call so follow-ups make sense
        self.state_file = Path(getattr(settings, "voice_state_file", "voice_state.json"))
        self.enabled = self._saved_enabled(getattr(settings, "voice_replies", True))

    # ---------- on / off (survives restarts) ----------
    def _saved_enabled(self, default: bool) -> bool:
        try:
            return bool(json.loads(self.state_file.read_text())["enabled"])
        except Exception:
            return default

    def set_enabled(self, on: bool):
        self.enabled = on
        try:
            self.state_file.write_text(json.dumps({"enabled": on}))
        except OSError as e:
            log.warning("voice state not saved: %s", e)
        if not on:
            self.waiting.clear()

    def _load_model(self):
        if self.model is None:
            from transcriber import load_model
            log.info("Loading voice Whisper model %s", self.s.voice_whisper_model)
            self.model = load_model(self.s.voice_whisper_model, self.s.whisper_device, threads=2)
        return self.model

    # ---------- lifecycle ----------
    def start(self, session):
        self.stop()
        self.session, self.loop = session, asyncio.get_running_loop()
        self.splitter, self.waiting, self.history = UtteranceSplitter(), {}, []
        self.heard = asyncio.Queue()
        self.tasks = [asyncio.create_task(t) for t in (self._ticker(), self._listen())]
        if self.enabled:
            self.warm_up()

    def warm_up(self):
        """Load speech-to-text in the background so the first answer is quick."""
        if self.loop is not None:
            self.loop.run_in_executor(self.exec, self._load_model)

    def stop(self):
        for t in self.tasks:
            t.cancel()
        self.tasks, self.session = [], None

    # ---------- audio in (voice receive thread) ----------
    def on_pcm(self, user, pcm: bytes):
        uid = user_id(user)
        if not self.enabled or self.session is None or self.loop is None or (self.bot.user and uid == self.bot.user.id):
            return
        for u in self.splitter.feed(uid, pcm, time.monotonic()):
            self.loop.call_soon_threadsafe(self.heard.put_nowait, (*u, time.monotonic()))

    async def _ticker(self):
        while True:
            await asyncio.sleep(0.25)
            now = time.monotonic()
            for u in self.splitter.flush(now):
                self.heard.put_nowait((*u, now))

    # ---------- hear -> answer in the call chat ----------
    def question(self, uid, text: str, at: float) -> str | None:
        """The question to answer for this utterance. None = not for Gloop (or just "hey Gloop": wait for the question)."""
        q = find_wake(text)
        if q is None:
            started = self.waiting.pop(uid, None)
            if started is not None and at - started <= WAKE_FOLLOWUP_SEC and text.strip():
                return text.strip()
            return None
        if not q:
            self.waiting[uid] = at  # said only the wake word; the next sentence is the question
            return None
        self.waiting.pop(uid, None)
        return q

    async def _listen(self):
        while True:
            uid, pcm, at = await self.heard.get()
            if not self.enabled:
                continue
            try:
                model = await self.loop.run_in_executor(self.exec, self._load_model)
                text = await self.loop.run_in_executor(self.exec, transcribe_utterance, model, pcm)
            except Exception:
                log.exception("voice transcription failed")
                continue
            if text:
                log.info("heard %s: %s", self.session.people.get(uid, uid) if self.session else uid, text)
            q = self.question(uid, text, at)
            if q:
                asyncio.create_task(self.answer(uid, q))

    async def answer(self, uid, q: str):
        """Typed answer in the voice channel's text chat (tables become spreadsheet images, like @Gloop)."""
        s = self.session
        if s is None:
            return
        member = s.channel.guild.get_member(uid) if uid else None
        name = getattr(member, "display_name", None) or s.people.get(uid) or "Someone"
        try:
            async with s.channel.typing():
                reply = await self.agent.voice_reply(q, name, s.channel, member, self.history)
        except Exception:
            log.exception("voice reply failed")
            reply = "Sorry, something broke on my end. Ask me again in a sec."
        self.history = (self.history + [{"role": "user", "content": f"{name}: {q}"}, {"role": "assistant", "content": reply}])[-8:]
        from discord_util import send_rich
        try:
            await send_rich(s.channel, reply, discord.AllowedMentions.none())
        except discord.DiscordException as e:
            log.warning("voice: can't post in call chat: %s", e)


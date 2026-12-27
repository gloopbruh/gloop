"""Local Whisper transcription (free, runs on this PC)."""
import os
import tempfile
import wave
from dataclasses import dataclass

from discord.opus import Decoder


@dataclass
class Segment:
    start: float  # seconds from the start of the call
    text: str
    speaker_id: int | None
    speaker: str


def load_model(name: str, device: str = "cpu", threads: int = 0):
    from faster_whisper import WhisperModel
    # int8 on CPU; "auto" device can pick CUDA without the CUDA libraries installed and crash later.
    # threads caps CPU use so transcribing never starves live voice playback (0 = library default).
    return WhisperModel(name, device=device, compute_type="int8", cpu_threads=threads)


def _write_wav(pcm: bytes, path: str) -> None:
    with wave.open(path, "wb") as wf:
        wf.setnchannels(Decoder.CHANNELS)
        wf.setsampwidth(Decoder.SAMPLE_SIZE // Decoder.CHANNELS)
        wf.setframerate(Decoder.SAMPLING_RATE)
        wf.writeframes(pcm)


def pcm_from_audio(audio_data) -> bytes:
    audio_data.file.seek(0)
    raw = audio_data.file.read()
    if raw.startswith(b"RIFF"):  # the sink formats to WAV on stop; strip its header
        raw = raw[44:]
    return raw


def transcribe_tracks(model, tracks: list[tuple[int | None, str, bytes]], offset: float) -> list[Segment]:
    """tracks = [(speaker_id, speaker_name, pcm)]. Returns segments with call-relative start times."""
    out: list[Segment] = []
    for sid, name, pcm in tracks:
        if len(pcm) < Decoder.SAMPLING_RATE * Decoder.SAMPLE_SIZE // 2:  # under half a second of audio
            continue
        fd, path = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            _write_wav(pcm, path)
            segments, _ = model.transcribe(path, language="en", vad_filter=True)
            for s in segments:
                text = s.text.strip()
                if text:
                    out.append(Segment(start=offset + s.start, text=text, speaker_id=sid, speaker=name))
        finally:
            os.unlink(path)
    return out


def format_transcript(segments: list[Segment]) -> str:
    if not segments:
        return "(no speech captured)"
    lines, prev = [], None
    for seg in sorted(segments, key=lambda s: s.start):
        stamp = f"[{int(seg.start // 3600):02d}:{int(seg.start % 3600 // 60):02d}:{int(seg.start % 60):02d}]"
        if seg.speaker != prev:
            lines.append(f"{stamp} **{seg.speaker}**: {seg.text}")
            prev = seg.speaker
        else:
            lines[-1] += f" {seg.text}"
    return "\n".join(lines)

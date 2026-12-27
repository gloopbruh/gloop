from recorder import BYTES_PER_SEC, MIN_GAP, ChunkSink, padding_needed, user_id
from transcriber import Segment, format_transcript


def test_padding_keeps_speakers_in_time():
    assert padding_needed(0.05, 0, 3840) == 0                       # jitter ignored
    pad = padding_needed(10.0, 0, 3840)
    assert abs(pad - (10 * BYTES_PER_SEC - 3840)) < 8 and pad % 4 == 0
    assert padding_needed(1.0, BYTES_PER_SEC, 3840) == 0             # already caught up


def test_optout_audio_never_stored():
    optout = {42}
    sink = ChunkSink(optout)
    sink.write(b"\x01" * 3840, 42)
    sink.write(b"\x01" * 3840, 7)
    assert 42 not in sink.audio_data and 7 in sink.audio_data
    optout.add(7)                                                    # opting out mid-call applies instantly
    before = sink.audio_data[7].file.tell()
    sink.write(b"\x01" * 3840, 7)
    assert sink.audio_data[7].file.tell() == before


def test_user_id_handles_members_ints_and_none():
    class M: id = 5
    assert user_id(M()) == 5 and user_id(9) == 9 and user_id(None) is None


def test_transcript_merges_speakers_in_order():
    segs = [Segment(65, "second", 2, "Zero"), Segment(3, "hey", 1, "Neo"), Segment(4, "whats up", 1, "Neo")]
    t = format_transcript(segs)
    assert t.splitlines() == ["[00:00:03] **Neo**: hey whats up", "[00:01:05] **Zero**: second"]
    assert format_transcript([]) == "(no speech captured)"



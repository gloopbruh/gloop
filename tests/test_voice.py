import array
import asyncio
from types import SimpleNamespace as NS

import config
import voice
from recorder import ChunkSink
from voice import BYTES_PER_SEC, UtteranceSplitter, VoiceChat, find_wake, to_whisper

PACKET = 3840  # 20 ms of 48 kHz stereo int16


def loud():
    return array.array("h", [3000, -3000] * (PACKET // 4)).tobytes()


def quiet():
    return b"\x00" * PACKET


def test_splitter_ends_utterance_after_silence():
    sp = UtteranceSplitter()
    t, out = 0.0, []
    for _ in range(50):                      # 1 s of speech
        out += sp.feed(1, loud(), t); t += 0.02
    for _ in range(30):                      # 0.6 s quiet: not yet
        out += sp.feed(1, quiet(), t); t += 0.02
    assert out == []
    for _ in range(15):                      # past 0.8 s of quiet: done
        out += sp.feed(1, quiet(), t); t += 0.02
    assert len(out) == 1 and out[0][0] == 1
    assert len(out[0][1]) >= BYTES_PER_SEC   # the whole sentence is in it


def test_splitter_flushes_when_packets_stop_and_keeps_speakers_apart():
    sp = UtteranceSplitter()
    for i in range(40):
        sp.feed("neo", loud(), i * 0.02)
        sp.feed("zero", loud(), i * 0.02)
    assert sp.flush(0.9) == []               # only 0.1 s since last packet
    done = sp.flush(2.0)
    assert sorted(u for u, _ in done) == ["neo", "zero"]
    assert sp.flush(5.0) == []


def test_splitter_ignores_silence_and_blips_and_caps_length():
    sp = UtteranceSplitter()
    assert sp.feed(1, quiet(), 0) == []              # silence never starts an utterance
    sp.feed(1, loud(), 0.0)                          # 20 ms cough
    assert sp.flush(2.0) == []
    sp = UtteranceSplitter(max_len=1)
    out = []
    for i in range(80):                              # 1.6 s nonstop talk, 1 s cap
        out += sp.feed(1, loud(), i * 0.02)
    assert len(out) == 1


def test_sink_hook_gets_live_audio_but_not_opted_out_people():
    got = []
    sink = ChunkSink({42}, on_pcm=lambda u, p: got.append(u))
    sink.write(loud(), 7)
    sink.write(loud(), 42)
    assert got == [7] and 7 in sink.audio_data
    broken = ChunkSink(set(), on_pcm=lambda u, p: 1 / 0)   # a voice bug never breaks recording
    broken.write(loud(), 7)
    assert 7 in broken.audio_data


def test_to_whisper_downsamples_to_16k_mono():
    same = array.array("h", [3000] * (PACKET // 2)).tobytes() * 50  # 1 s, left = right
    a = to_whisper(same)
    assert a.dtype.name == "float32" and abs(len(a) - 16000) <= 1 and 0.08 < float(a.max()) < 0.1


def test_voice_toggle_command_and_saved_state(tmp_path):
    assert voice.VOICE_CMD.match("<@123> voice off").group(1) == "off"
    assert voice.VOICE_CMD.match("<@!123> turn voice replies ON.").group(1) == "ON"
    assert voice.VOICE_CMD.match("<@123> what's the voice plan for off days") is None
    st = NS(voice_state_file=tmp_path / "v.json", voice_replies=True)
    vc = VoiceChat(st, None, NS(user=None))
    assert vc.enabled
    vc.set_enabled(False)
    assert not VoiceChat(st, None, NS(user=None)).enabled           # stays off after a restart
    got = []
    vc.session, vc.loop, vc.heard = object(), NS(call_soon_threadsafe=lambda *a: got.append(a)), None
    vc.on_pcm(7, loud())                                              # off: not even transcribed
    assert got == [] and vc.splitter._buf == {}


def test_voice_off_still_records_for_notes(tmp_path):
    st = NS(voice_state_file=tmp_path / "v.json", voice_replies=False)
    vc = VoiceChat(st, None, NS(user=None))
    sink = ChunkSink(set(), on_pcm=vc.on_pcm)
    sink.write(loud(), 7)
    assert not vc.enabled and 7 in sink.audio_data                  # notes audio kept, voice chat ignored
def test_answer_is_typed_in_the_call_chat():
    sent = []

    class Typing:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Ch:
        guild = NS(get_member=lambda uid: NS(display_name="Neo"))
        name = "Build Together"

        def typing(self):
            return Typing()

        async def send(self, content=None, files=None, allowed_mentions=None):
            sent.append(content)

    class FakeAgent:
        async def voice_reply(self, q, name, ch, member, history):
            assert name == "Neo" and q == "what's on my plate"
            return "You've got two tasks due today: the Acme quote and the Bolt follow-up."

    vc = VoiceChat(NS(), FakeAgent(), NS(user=None))
    vc.session = NS(channel=Ch(), people={})
    asyncio.run(vc.answer(5, "what's on my plate"))
    assert sent == ["You've got two tasks due today: the Acme quote and the Bolt follow-up."]
    assert len(vc.history) == 2




def test_gloop_wake_word_rules():
    assert find_wake("Hey Gloop, what's a vtable?") == "what's a vtable"
    assert find_wake("yo glup how do I read the IAT") == "how do I read the IAT"
    assert find_wake("gloop, open the PE header thread") == "open the PE header thread"
    assert find_wake("what's an RVA again, Gloop?") == "what's an RVA again"
    assert find_wake("hey glue explain TLS callbacks") == "explain TLS callbacks"
    assert find_wake("hey Gloop") == ""
    for normal in ["we need more glue for the case", "the group call is at 9", "stage two is done"]:
        assert find_wake(normal) is None

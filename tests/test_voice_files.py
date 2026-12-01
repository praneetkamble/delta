"""Voice without a microphone (WAV files) and the optional Piper voice. Runs without whisper, Piper or speakers:
the speech-to-text and the Piper voice are replaced by small fakes."""
import io
import time
import wave

import numpy as np
import pytest

from delta.cli import main
from delta.config import Config
from delta.voice import (FileListener, PiperSpeaker, Speaker, VoiceController, choose_tts_backend, make_speaker,
                         piper_wav_bytes, read_wav_mono16k)


def write_wav(path, samples, rate=16000, channels=1):
    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return path


class FakePiperVoice:
    """Stands in for piper.PiperVoice: writes 0.1 s of silence per word."""

    def __init__(self):
        self.texts = []

    def synthesize_wav(self, text, wav_file):
        self.texts.append(text)
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(22050)
        wav_file.writeframes(b"\x00\x00" * 2205 * max(1, len(text.split())))


class OldApiPiperVoice:
    """piper-tts 1.2 had synthesize(text, wav_file) instead of synthesize_wav."""

    def synthesize(self, text, wav_file):
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(b"\x00\x00" * 160)


# ---- reading WAV files -------------------------------------------------------------------------

def test_read_wav_keeps_16k_mono(tmp_path):
    a = read_wav_mono16k(write_wav(tmp_path / "a.wav", np.full(1600, 0.5)))
    assert a.dtype == np.float32 and len(a) == 1600 and abs(float(a.mean()) - 0.5) < 1e-3


def test_read_wav_resamples_and_downmixes(tmp_path):
    stereo = np.stack([np.full(4410, 0.2), np.full(4410, 0.6)], axis=1).reshape(-1)  # 0.1 s at 44.1 kHz
    a = read_wav_mono16k(write_wav(tmp_path / "s.wav", stereo, rate=44100, channels=2))
    assert len(a) == 1600 and abs(float(a.mean()) - 0.4) < 1e-3


def test_read_wav_rejects_8bit(tmp_path):
    p = tmp_path / "b.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1); w.setsampwidth(1); w.setframerate(8000); w.writeframes(b"\x80" * 80)
    with pytest.raises(ValueError):
        read_wav_mono16k(p)


# ---- FileListener + VoiceController --------------------------------------------------------------

def test_file_listener_hears_files_in_order(tmp_path):
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    a.write_bytes(b""); b.write_bytes(b"")
    lis = FileListener([a, b], lambda p: {"a.wav": " volume 30 ", "b.wav": "yes"}[p.name])
    assert lis.listen() == "volume 30" and lis.listen() == "yes" and lis.listen() == ""


def test_file_listener_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        FileListener([tmp_path / "nope.wav"], lambda p: "x").listen()


class Said:
    def __init__(self):
        self.said = []

    def say(self, t):
        self.said.append(t)


def test_file_voice_runs_command(eng, adapter, tmp_path):
    f = tmp_path / "q.wav"; f.write_bytes(b"")
    sp = Said()
    assert VoiceController(eng, FileListener([f], lambda p: "volume 35"), sp).trigger() == "volume 35"
    assert adapter.volume == 35 and "35" in sp.said[0]


def test_file_voice_risky_action_needs_second_file(eng, home, tmp_path):
    doc = home / "Documents" / "old.txt"; doc.write_text("x")
    q = tmp_path / "q.wav"; q.write_bytes(b"")
    VoiceController(eng, FileListener([q], lambda p: "delete old.txt"), Said()).trigger()
    assert doc.exists() and eng.pending  # nothing deleted without a spoken yes


# ---- choosing a text-to-speech backend ------------------------------------------------------------

def test_choose_backend(tmp_path):
    model = tmp_path / "v.onnx"; model.write_bytes(b"x")
    yes, no = (lambda m: True), (lambda m: False)
    assert choose_tts_backend("auto", str(model), have=yes) == "piper"
    assert choose_tts_backend("auto", str(model), have=no) == "pyttsx3"
    assert choose_tts_backend("auto", "", have=yes) == "pyttsx3"
    assert choose_tts_backend("auto", str(tmp_path / "missing.onnx"), have=yes) == "pyttsx3"
    assert choose_tts_backend("pyttsx3", str(model)) == "pyttsx3"
    assert choose_tts_backend("none", str(model)) == "none"
    assert choose_tts_backend("piper", str(model)) == "piper"


@pytest.mark.parametrize("backend,model", [("piper", ""), ("piper", "/nope/v.onnx"), ("espeak", "")])
def test_choose_backend_errors(backend, model):
    with pytest.raises(ValueError):
        choose_tts_backend(backend, model)


def test_make_speaker(tmp_path, monkeypatch):
    model = tmp_path / "v.onnx"; model.write_bytes(b"x")
    monkeypatch.setattr("delta.voice._importable", lambda m: True)
    assert isinstance(make_speaker(Config({"voice": {"piper_model": str(model)}})), PiperSpeaker)
    assert isinstance(make_speaker(Config({"voice": {}})), Speaker)
    assert make_speaker(Config({"voice": {"speak_replies": False}})) is None
    assert make_speaker(Config({"voice": {"tts_backend": "none"}})) is None


# ---- Piper ---------------------------------------------------------------------------------------

def test_piper_wav_bytes_is_a_valid_wav():
    data = piper_wav_bytes(FakePiperVoice(), "hello there")
    with wave.open(io.BytesIO(data)) as w:
        assert w.getframerate() == 22050 and w.getnframes() == 4410


def test_piper_wav_bytes_old_api():
    with wave.open(io.BytesIO(piper_wav_bytes(OldApiPiperVoice(), "hi"))) as w:
        assert w.getnframes() == 160


def test_piper_speaker_speaks_in_order_off_thread():
    played, voice = [], FakePiperVoice()
    sp = PiperSpeaker("v.onnx", loader=lambda p: voice, player=played.append)
    sp.say("Volume set to 30%. See https://example.com")
    sp.say("Done")
    sp.stop()
    sp._thread.join(timeout=5)
    assert voice.texts == ["Volume set to 30%. See a link", "Done"] and len(played) == 2
    assert all(p[:4] == b"RIFF" for p in played)


def test_piper_speaker_goes_quiet_if_model_fails():
    def broken(_):
        raise RuntimeError("bad model")
    sp = PiperSpeaker("v.onnx", loader=broken, player=lambda b: None)
    sp.say("hello")
    sp._thread.join(timeout=5)
    assert sp.available is False
    sp.say("ignored")  # no error, no new thread


# ---- CLI ----------------------------------------------------------------------------------------

@pytest.fixture
def cfgfile(tmp_path):
    home = tmp_path / "h"
    (home / "Downloads").mkdir(parents=True)
    model = tmp_path / "voice.onnx"; model.write_bytes(b"x")
    p = tmp_path / "config.yaml"
    p.write_text(f"data_dir: {tmp_path / 'data'}\nsafety:\n  allowed_folders: ['{home / 'Downloads'}']\n"
                 f"voice:\n  piper_model: '{model}'\n")
    return str(p)


@pytest.fixture
def fake_stt(monkeypatch):
    heard = {}
    monkeypatch.setattr("delta.voice.Listener.transcribe", lambda self, path: heard.get(path.name, ""))
    return heard


def test_cli_voice_file(cfgfile, tmp_path, capsys, fake_stt):
    q = write_wav(tmp_path / "q.wav", np.zeros(160))
    fake_stt["q.wav"] = "volume 25"
    assert main(["--config", cfgfile, "voice-file", str(q)]) == 0
    out = capsys.readouterr().out
    assert "heard › volume 25" in out and "Volume set to 25%" in out


def test_cli_voice_file_confirm_with_second_file(cfgfile, tmp_path, capsys, fake_stt):
    q, a = write_wav(tmp_path / "q.wav", np.zeros(160)), write_wav(tmp_path / "a.wav", np.zeros(160))
    fake_stt.update({"q.wav": "restart", "a.wav": "yes"})
    main(["--config", cfgfile, "voice-file", str(q), str(a)])
    assert "Restarting in 30 seconds" in capsys.readouterr().out


def test_cli_voice_file_without_answer_cancels(cfgfile, tmp_path, capsys, fake_stt):
    q = write_wav(tmp_path / "q.wav", np.zeros(160))
    fake_stt["q.wav"] = "restart"
    main(["--config", cfgfile, "voice-file", str(q)])
    out = capsys.readouterr().out
    assert "Restarting" not in out and "cancel" in out.lower()


def test_cli_voice_file_heard_nothing(cfgfile, tmp_path, capsys, fake_stt):
    q = write_wav(tmp_path / "q.wav", np.zeros(160))
    assert main(["--config", cfgfile, "voice-file", str(q)]) == 1
    assert "didn't hear" in capsys.readouterr().out


def test_cli_voice_file_missing(cfgfile, tmp_path, capsys):
    assert main(["--config", cfgfile, "voice-file", str(tmp_path / "nope.wav")]) == 1
    assert "No such file" in capsys.readouterr().out


def test_cli_reply_wav(cfgfile, tmp_path, monkeypatch, capsys, fake_stt):
    voice = FakePiperVoice()
    monkeypatch.setattr("delta.voice.load_piper_voice", lambda p: voice)
    q = write_wav(tmp_path / "q.wav", np.zeros(160))
    fake_stt["q.wav"] = "volume 40"
    out = tmp_path / "reply.wav"
    assert main(["--config", cfgfile, "voice-file", str(q), "--reply-wav", str(out)]) == 0
    assert out.read_bytes()[:4] == b"RIFF" and "40" in voice.texts[0]


def test_cli_say_reply_wav(cfgfile, tmp_path, monkeypatch):
    voice = FakePiperVoice()
    monkeypatch.setattr("delta.voice.load_piper_voice", lambda p: voice)
    out = tmp_path / "r.wav"
    assert main(["--config", cfgfile, "say", "volume", "15", "--reply-wav", str(out)]) == 0
    assert out.exists() and "15" in voice.texts[0]


def test_cli_reply_wav_without_piper_model(tmp_path, capsys):
    p = tmp_path / "c.yaml"
    p.write_text(f"data_dir: {tmp_path / 'data'}\n")
    assert main(["--config", str(p), "say", "volume", "15", "--reply-wav", str(tmp_path / "r.wav")]) == 1
    assert "piper_model" in capsys.readouterr().out and not (tmp_path / "r.wav").exists()


# ---- whisper-style text clean-up ------------------------------------------------------------------

@pytest.mark.parametrize("raw,clean", [
    ("Remind me at 6 p.m. to call mom.", "Remind me at 6 pm to call mom."),
    ("wake me at 7:30 a.m.", "wake me at 7:30 am"),
    ("  volume   30 ", "volume 30"),
    ("P.M. is fine", "pm is fine"),
    ("open p.mafia", "open p.mafia"),
])
def test_normalize_transcript(raw, clean):
    from delta.voice import normalize_transcript
    assert normalize_transcript(raw) == clean


def test_spoken_pm_reminder_is_understood(eng, tmp_path):
    f = tmp_path / "q.wav"; f.write_bytes(b"")
    sp = Said()
    VoiceController(eng, FileListener([f], lambda p: "Remind me at 6 p.m. to call mom."), sp).trigger()
    assert "didn't catch" not in sp.said[0].lower() and "call mom" in sp.said[0].lower()

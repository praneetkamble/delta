"""Optional voice: hotkey -> record -> speech-to-text -> engine -> spoken reply.

STT: faster-whisper (offline, preferred) or Google via SpeechRecognition (online, used only if whisper isn't installed).
TTS: Piper (offline neural voice, optional) or pyttsx3 (Windows SAPI5). All heavy imports are lazy.
The microphone and speaker paths are NOT tested on real hardware in the build environment; the control flow is tested
with fakes, and the file path (WAV in -> whisper -> engine -> Piper -> WAV out) was run for real on Linux.
"""
from __future__ import annotations

import io
import logging
import queue
import re
import sys
import threading
import wave
from pathlib import Path
from typing import Any, Callable, Protocol

log = logging.getLogger("delta")


class STT(Protocol):
    def listen(self) -> str: ...


class TTS(Protocol):
    def say(self, text: str) -> None: ...


def shorten_for_speech(text: str, limit: int = 280) -> str:
    t = re.sub(r"https?://\S+", "a link", text)
    t = re.sub(r"[#*_`•☐☑📁📄⚠]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= limit else t[:limit].rsplit(" ", 1)[0] + "."


def normalize_transcript(text: str) -> str:
    """Whisper writes times as "6 p.m." / "7:30 a.m."; the command parser expects "6 pm". Also drops stray edge spaces."""
    t = re.sub(r"\b([ap])\.\s?m\.?(?=\s|$|[,!?])", lambda m: m.group(1).lower() + "m", text.strip(), flags=re.I)
    return re.sub(r"\s+", " ", t)


class _QueuedSpeaker:
    """Speaks on one worker thread fed by a queue, so say() never blocks the caller."""

    def __init__(self) -> None:
        self._q: "queue.Queue[str | None]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self.available = True

    def _setup(self) -> Any:  # returns the per-thread engine, or raises
        return None

    def _speak(self, engine: Any, text: str) -> None:
        raise NotImplementedError

    def _worker(self) -> None:
        try:
            eng = self._setup()
        except Exception as e:
            log.warning("text-to-speech unavailable: %s", e)
            self.available = False
            return
        while True:
            item = self._q.get()
            if item is None:
                return
            try:
                self._speak(eng, item)
            except Exception:
                log.exception("tts failed")

    def say(self, text: str) -> None:
        if not self.available:
            return
        if not self._thread:
            self._thread = threading.Thread(target=self._worker, name="delta-tts", daemon=True)
            self._thread.start()
        self._q.put(shorten_for_speech(text))

    def stop(self) -> None:
        self._q.put(None)


class Speaker(_QueuedSpeaker):
    """pyttsx3 (SAPI5 on Windows). pyttsx3 must be driven from one thread, hence the worker."""

    def __init__(self, rate: int = 185):
        super().__init__()
        self.rate = rate

    def _setup(self) -> Any:  # pragma: no cover - needs SAPI5
        import pyttsx3  # type: ignore
        eng = pyttsx3.init()
        eng.setProperty("rate", self.rate)
        return eng

    def _speak(self, eng: Any, text: str) -> None:  # pragma: no cover - needs SAPI5
        eng.say(text)
        eng.runAndWait()


def load_piper_voice(model_path: str | Path) -> Any:
    from piper import PiperVoice  # type: ignore
    return PiperVoice.load(str(model_path))


def piper_wav_bytes(voice: Any, text: str) -> bytes:
    """Synthesize text with a loaded Piper voice and return a complete WAV file as bytes."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        if hasattr(voice, "synthesize_wav"):  # piper-tts >= 1.3
            voice.synthesize_wav(text, w)
        else:  # older piper-tts 1.2
            voice.synthesize(text, w)
    return buf.getvalue()


def play_wav_bytes(data: bytes) -> None:  # pragma: no cover - needs speakers
    if sys.platform == "win32":
        import winsound
        winsound.PlaySound(data, winsound.SND_MEMORY)
        return
    import numpy as np  # type: ignore
    import sounddevice as sd  # type: ignore
    with wave.open(io.BytesIO(data), "rb") as w:
        rate = w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    sd.play(pcm, rate)
    sd.wait()


class PiperSpeaker(_QueuedSpeaker):
    """Offline neural voice (Piper). Sounds far less robotic than SAPI5 and needs no internet.

    `loader` and `player` are injectable so tests can run without the model or speakers.
    """

    def __init__(self, model_path: str | Path, loader: Callable[[Any], Any] = load_piper_voice,
                 player: Callable[[bytes], None] = play_wav_bytes):
        super().__init__()
        self.model_path, self._loader, self._player = model_path, loader, player

    def _setup(self) -> Any:
        return self._loader(self.model_path)

    def _speak(self, voice: Any, text: str) -> None:
        self._player(piper_wav_bytes(voice, text))


def _importable(mod: str) -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


def choose_tts_backend(backend: str, piper_model: str | None, have=_importable) -> str:
    """Pick 'piper', 'pyttsx3' or 'none'. 'auto' prefers Piper when a voice model file is set and piper is installed."""
    backend = (backend or "auto").lower()
    model_ok = bool(piper_model) and Path(str(piper_model)).expanduser().is_file()
    if backend == "none":
        return "none"
    if backend == "piper":
        if not model_ok:
            raise ValueError(f"voice.tts_backend is 'piper' but voice.piper_model is not a file: {piper_model!r}")
        return "piper"
    if backend == "pyttsx3":
        return "pyttsx3"
    if backend != "auto":
        raise ValueError(f"unknown voice.tts_backend {backend!r} (use auto, piper, pyttsx3 or none)")
    if model_ok and have("piper"):
        return "piper"
    return "pyttsx3"


def make_speaker(cfg: Any) -> "TTS | None":
    """Build the speaker described by the voice.* config keys, or None when replies should not be spoken."""
    if not cfg.get("voice.speak_replies", True):
        return None
    model = cfg.get("voice.piper_model", "") or ""
    kind = choose_tts_backend(str(cfg.get("voice.tts_backend", "auto")), model)
    if kind == "piper":
        return PiperSpeaker(Path(model).expanduser())
    if kind == "pyttsx3":
        return Speaker()
    return None


class Listener:  # pragma: no cover - needs a microphone
    def __init__(self, backend: str = "auto", model: str = "base.en", max_record_s: int = 15, compute_type: str = "float32"):
        self.backend, self.model_name, self.max_s, self.compute_type = backend, model, max_record_s, compute_type
        self._model: Any = None

    def _record(self):
        import numpy as np  # type: ignore
        import sounddevice as sd  # type: ignore
        rate, chunk = 16000, 4800
        frames, silent, started = [], 0, False
        with sd.InputStream(samplerate=rate, channels=1, dtype="float32") as stream:
            for _ in range(int(self.max_s * rate / chunk)):
                data, _ = stream.read(chunk)
                rms = float(np.sqrt(np.mean(np.square(data))))
                if rms > 0.015:
                    started, silent = True, 0
                elif started:
                    silent += 1
                if started:
                    frames.append(data)
                if started and silent >= 4:  # ~1.2 s of quiet after speech
                    break
        return np.concatenate(frames).flatten() if frames else None

    def listen(self) -> str:
        audio = self._record()
        if audio is None:
            return ""
        return self.transcribe(audio)

    def transcribe(self, audio: Any) -> str:
        """Speech-to-text for a 16 kHz float32 array, or a path to an audio file (whisper only)."""
        backend = self.backend
        if backend in ("auto", "faster-whisper"):
            try:
                from faster_whisper import WhisperModel  # type: ignore
                if self._model is None:
                    self._model = WhisperModel(self.model_name, device="cpu", compute_type=self.compute_type)
                src = audio
                if isinstance(audio, (str, Path)):
                    # Decode WAV ourselves: faster-whisper's own decoder (PyAV) breaks with some PyAV versions.
                    src = read_wav_mono16k(audio) if str(audio).lower().endswith(".wav") else str(audio)
                segs, _ = self._model.transcribe(src, language="en", vad_filter=True)
                return " ".join(s.text.strip() for s in segs).strip()
            except ImportError:
                if backend == "faster-whisper":
                    raise
        if isinstance(audio, (str, Path)):
            audio = read_wav_mono16k(audio)
        import speech_recognition as sr  # type: ignore
        import numpy as np  # type: ignore
        pcm = (audio * 32767).astype(np.int16).tobytes()
        try:
            return sr.Recognizer().recognize_google(sr.AudioData(pcm, 16000, 2))  # online!
        except sr.UnknownValueError:
            return ""


def read_wav_mono16k(path: str | Path) -> Any:
    """Read a 16-bit PCM WAV file into a mono float32 array at 16 kHz (simple linear resample if needed)."""
    import numpy as np  # type: ignore
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("only 16-bit PCM WAV files are supported")
        rate, ch = w.getframerate(), w.getnchannels()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    if rate != 16000 and len(pcm):
        n = int(round(len(pcm) * 16000 / rate))
        pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


class FileListener:
    """An STT source that 'hears' recorded files one by one, so voice can be used and tested without a microphone."""

    def __init__(self, paths: list[str | Path], transcribe: Callable[[Any], str]):
        self.paths = [Path(p) for p in paths]
        self._transcribe = transcribe

    def listen(self) -> str:
        if not self.paths:
            return ""
        p = self.paths.pop(0)
        if not p.is_file():
            raise FileNotFoundError(p)
        return (self._transcribe(p) or "").strip()


class VoiceController:
    def __init__(self, engine: Any, listener: STT, speaker: TTS | None = None, session: str = "voice"):
        self.engine, self.listener, self.speaker, self.session = engine, listener, speaker, session
        self._busy = threading.Lock()

    def _say(self, text: str) -> None:
        if self.speaker and text:
            self.speaker.say(text)

    def trigger(self) -> str | None:
        """One push-to-talk round. Returns the heard text (or None)."""
        if not self._busy.acquire(blocking=False):
            return None
        try:
            if self.engine.ctx.killed.is_set():
                return None
            heard = normalize_transcript(self.listener.listen() or "")
            if not heard:
                self._say("I didn't hear anything.")
                return None
            self.engine.ctx.emit("voice", text=heard)
            reply = self.engine.handle_message(heard, origin="voice", session=self.session)
            self._say(reply.text)
            if reply.pending and not self.engine.ctx.killed.is_set():
                self._say("Say yes to confirm, or no to cancel.")
                answer = normalize_transcript(self.listener.listen() or "")
                if answer:
                    r2 = self.engine.handle_message(answer, origin="voice", session=self.session)
                    self._say(r2.text)
            return heard
        finally:
            self._busy.release()

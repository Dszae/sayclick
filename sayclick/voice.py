"""Speech to text on this PC. Audio never leaves the machine."""

import importlib.util
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices

RATE = 16_000
log = logging.getLogger("sayclick")
SILENCE_AFTER = 0.35 # seconds of quiet that end a sentence, on top of the 0.3 or so the detector lags
HEAD_START = 0.04    # seconds of quiet before transcribing, in case the sentence is over
GIVE_UP = 6.0        # seconds without speech before starting over
LONGEST = 60.0
FAINT = 0.003        # peaks below this for a while: muted, or far too quiet to use
IDLE_LIMIT = 90.0    # seconds without speech before the microphone turns itself off
LANGUAGES = {"en": "English", "ne": "Nepali", "mixed": "Nepali and English", "auto": "Detect any language"}
# Whisper hears short Nepali as one of its neighbours, so their share counts as Nepali too.
NEAR_NEPALI = {"ne", "hi", "mr", "sa", "bn", "pa", "gu", "as", "ur"}
TERMS = ["Chrome", "Edge", "VS Code", "Notepad", "File Explorer", "Premiere Pro", "After Effects", "Python", "GitHub",
         "terminal", "commit", "localhost", "JSON", "API", "SayClick"]


def nepali_or_english(shares: list[tuple[str, float]]) -> str:
    """Choose between the two languages, whatever else Whisper thought it might be."""
    nepali = sum(p for code, p in shares if code in NEAR_NEPALI)
    return "ne" if nepali > dict(shares).get("en", 0.0) else "en"


def hint(names: list[str], limit: int = 400) -> str:
    """Words Whisper should expect. Its prompt is short, so the user's own words come first."""
    out: list[str] = []
    for name in dict.fromkeys(n.strip() for n in [*names, *TERMS]):
        if name and sum(map(len, out)) + 2 * len(out) + len(name) <= limit:
            out.append(name)
    return ", ".join(out)


def speech_at_end(audio: np.ndarray, new: int) -> bool:
    """Is someone talking in the last `new` samples? Tells a voice from fans and most music, which loudness can't."""
    from faster_whisper.vad import get_vad_model

    return float(np.ravel(get_vad_model()(audio))[-(-(-new // 512)):].max()) > 0.5


class Endpointer:
    """Decides when the speaker has finished."""
    WINDOW = 512 * 31  # the detector works in blocks of 512 and needs about a second of context

    def __init__(self):
        self.elapsed = self.quiet = 0.0
        self.heard = False
        self._tail = np.zeros(self.WINDOW, np.float32)
        self._new = 0

    def feed(self, chunk: np.ndarray) -> bool:
        self._tail = np.concatenate([self._tail, chunk])[-self.WINDOW:]
        self._new += len(chunk)
        if self._new < RATE // 20:  # some microphones send tiny pieces
            return False
        seconds = self._new / RATE
        self.elapsed += seconds
        if speech_at_end(self._tail, self._new):
            self.heard, self.quiet = True, 0.0
        else:
            self.quiet += seconds
        self._new = 0
        return (self.heard and self.quiet > SILENCE_AFTER) or self.elapsed > LONGEST \
            or (not self.heard and self.elapsed > GIVE_UP)


def _load_model(language: str = "en"):
    from faster_whisper import WhisperModel

    spec = importlib.util.find_spec("nvidia")
    if spec:
        for root in spec.submodule_search_locations:
            for folder in Path(root).glob("*/bin"):
                os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"
    try:
        model = WhisperModel("large-v3-turbo", device="cuda", compute_type="int8_float16")
        list(model.transcribe(np.zeros(RATE, np.float32), language="en")[0])  # fails here if CUDA is incomplete
        return model
    except (RuntimeError, ValueError):
        # base.en knows only English. The multilingual "small" is slower but the smallest that copes with Nepali.
        return WhisperModel("base.en" if language == "en" else "small", device="cpu", compute_type="int8")


class Voice(QObject):
    heard = Signal(str)
    failed = Signal(str)
    level = Signal(float)
    listening = Signal(bool)

    def __init__(self):
        super().__init__()
        self._source = self._device = self._ends = None
        self._name = "the microphone"
        self._chunks: list[np.ndarray] = []
        self._early = None  # transcription started during the pause
        self._idle = 0.0
        self._dead = 0.0    # seconds of pure silence since the start, or None once there was sound
        self.busy = False   # a task is running, so stay on however quiet it gets
        self.muted = False  # the app itself is speaking
        self._ears = ThreadPoolExecutor(1)  # one at a time keeps sentences in order
        self._model = None
        self.language = "auto"
        self.names: list[str] = []  # app, workflow and corrected names to listen for
        self._lock = threading.Lock()

    def set_language(self, language: str) -> None:
        if language not in LANGUAGES or language == self.language:
            return
        with self._lock:
            # The small English model has to make way for one that knows other languages, and back.
            if self._model is not None and ("en" in (language, self.language)) and self._model.model.device == "cpu":
                self._model = None
            self.language = language

    def warm_up(self) -> None:
        threading.Thread(target=self._try_model, daemon=True).start()

    def _try_model(self):
        with self._lock:
            if self._model is None:
                try:
                    self._model = _load_model(self.language)
                except Exception as e:  # no model on disk and no network, for instance
                    self.failed.emit(f"Voice isn't available: {e}")
            return self._model

    @property
    def active(self) -> bool:
        return self._source is not None

    def start(self) -> None:
        """Listen until stop(), sending each sentence as it ends."""
        if self.active:
            return
        mic = QMediaDevices.defaultAudioInput()
        fmt = QAudioFormat()
        fmt.setSampleRate(RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if mic.isNull() or not mic.isFormatSupported(fmt):
            self.failed.emit("I can't find a microphone I can use.")
            return
        self._chunks, self._ends, self._idle, self._dead, self._early = [], Endpointer(), 0.0, 0.0, None
        self._name = mic.description()
        self._source = QAudioSource(mic, fmt)
        self._device = self._source.start()
        if self._device is None:
            self._source = None
            self.failed.emit("Windows wouldn't open the microphone. Check its privacy settings.")
            return
        self._device.readyRead.connect(self._read)
        self.listening.emit(True)

    def stop(self) -> None:
        if self.active:
            self._source.stop()
            self._source = self._device = None
            self.listening.emit(False)

    def _read(self) -> None:
        if self.active:
            self.feed(np.frombuffer(bytes(self._device.readAll()), np.int16).astype(np.float32) / 32768)

    def feed(self, chunk: np.ndarray) -> None:
        if self.muted:
            self._chunks, self._ends, self._early = [], Endpointer(), None
            return
        if self._dead is not None and len(chunk):
            self._dead = None if np.abs(chunk).max() > FAINT else self._dead + len(chunk) / RATE
            if self._dead and self._dead > 5:
                self._dead = None
                self.failed.emit(f"I can't hear anything from {self._name}. If you're speaking, it's muted or "
                                 "too quiet. Check the mute button on the headset, then Windows sound settings.")
        self._chunks.append(chunk)
        done = self._ends.feed(chunk)
        if len(chunk):
            self.level.emit(min(1.0, float(np.abs(chunk).max()) * 2))
        if not self._ends.heard:
            while sum(map(len, self._chunks[1:])) > RATE // 2:  # keep half a second, so first words aren't clipped
                self._chunks.pop(0)
        if self._ends.quiet == 0 and self._early:  # still talking after all
            self._early.cancel()
            self._early = None
        elif self._ends.heard and self._ends.quiet > HEAD_START and not self._early:
            self._early = self._ears.submit(self._transcribe, np.concatenate(self._chunks))
        if not done:
            return
        early, ends = self._early, self._ends
        audio = np.concatenate(self._chunks)
        self._chunks, self._ends, self._early = [], Endpointer(), None
        if ends.heard:
            self._idle = 0.0
            early = early or self._ears.submit(self._transcribe, audio)
            log.info("you stopped talking about %.1fs ago", ends.quiet)
            self._ears.submit(lambda: early.result() and self.heard.emit(early.result()))
        else:
            self._idle += ends.elapsed
            if self._idle > IDLE_LIMIT and not self.busy:
                self.stop()

    def _transcribe(self, audio: np.ndarray) -> str:
        model = self._try_model()
        if model is None:
            return ""
        try:
            language = {"auto": None, "mixed": None}.get(self.language, self.language)
            if not model.model.is_multilingual:
                language = "en"
            elif self.language == "mixed":
                language = nepali_or_english(model.detect_language(audio)[2])
            segments, _ = model.transcribe(audio, language=language, beam_size=5 if language == "ne" else 1, vad_filter=True,
                                           condition_on_previous_text=False, hotwords=hint(self.names))
            return " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.6).strip()
        except Exception as e:
            self.failed.emit(f"I couldn't transcribe that: {e}")
            return ""

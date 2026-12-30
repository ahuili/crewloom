"""Offline ASR. Temporary numbered speakers are scoped to one meeting on one device."""

import importlib.util
import io
import sys
import threading
import time
import wave
from pathlib import Path

from .base import require
from .meetings import duration

BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
MODELS = BASE / "models" if (BASE / "models").is_dir() else BASE / ".work/models"


class Recognizer:
    def __init__(self):
        self.lock = threading.Lock()
        self.speech = None
        self.speaker = None
        self.last = 0
        self.groups = {}

    def available(self):
        return (MODELS / "model.int8.onnx").is_file() and importlib.util.find_spec("sherpa_onnx") is not None

    def load(self):
        require(self.available(), "当前运行环境没有本机听写模型，请通过 Crewloom.app 录音。", 409)
        if not self.speech:
            import sherpa_onnx

            self.speech = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(MODELS / "model.int8.onnx"),
                tokens=str(MODELS / "tokens.txt"),
                num_threads=3,
                language="auto",
                use_itn=True,
            )
            if (MODELS / "speaker.onnx").is_file():
                config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                    model=str(MODELS / "speaker.onnx"), num_threads=2
                )
                self.speaker = sherpa_onnx.SpeakerEmbeddingExtractor(config)

    def unload_if_idle(self):
        if time.monotonic() - self.last > 300:
            with self.lock:
                if time.monotonic() - self.last > 300:
                    self.speech = self.speaker = None
                    self.groups = {}

    def forget(self, scope):
        with self.lock:
            self.groups.pop(scope, None)

    def identify(self, group, audio):
        import numpy as np

        stream = self.speaker.create_stream()
        stream.accept_waveform(16000, audio)
        stream.input_finished()
        if not self.speaker.is_ready(stream):
            return "现场"
        embedding = np.array(self.speaker.compute(stream))
        embedding /= max(np.linalg.norm(embedding), 1e-6)
        samples = self.groups.setdefault(group, [])
        if samples:
            scores = np.array(samples) @ embedding
            best = int(scores.argmax())
            if scores[best] > 0.48:
                merged = samples[best] * 0.8 + embedding * 0.2
                samples[best] = merged / max(np.linalg.norm(merged), 1e-6)
                return f"发言人 {best + 1}"
        if len(samples) >= 16:
            return "现场"
        samples.append(embedding)
        return f"发言人 {len(samples)}"

    def transcribe(self, group, wav, identify=True):
        duration(wav)
        with self.lock:
            self.last = time.monotonic()
            self.load()
            import numpy as np

            with wave.open(io.BytesIO(wav), "rb") as source:
                samples = (
                    np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype("float32") / 32768
                )
            if np.max(np.abs(samples)) < 0.003:
                return {"body": "", "speaker": "现场"}
            stream = self.speech.create_stream()
            stream.accept_waveform(16000, samples)
            self.speech.decode_stream(stream)
            body = stream.result.text.strip()
            speaker = (
                self.identify(group, samples)
                if identify and body and self.speaker and len(samples) >= 20000
                else "现场"
            )
            return {"body": body, "speaker": speaker}

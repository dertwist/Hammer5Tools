"""Pull-mode mixer: renders scheduled sound instances to 16-bit stereo for QAudioSink."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

import numpy
from PySide6.QtCore import QIODevice

OUTPUT_RATE = 48000
OUTPUT_CHANNELS = 2
BYTES_PER_FRAME = OUTPUT_CHANNELS * 2


@dataclass(frozen=True)
class Voice:
    """One scheduled instance ready to mix; times are timeline seconds."""

    start: float
    end: float | None
    samples: numpy.ndarray  # (frames, channels) float32
    rate: int
    file_offset: float
    pitch: float
    gain_left: float
    gain_right: float
    loop_start: int
    loop_end: int
    time_curve: tuple[numpy.ndarray, numpy.ndarray] | None = None
    node: int = -1


def stereo_gains(gain: float, position, listener) -> tuple[float, float]:
    """Constant-power pan from the source azimuth; Source 2 faces +X with +Y on the left."""
    if position is None:
        return gain, gain
    dx, dy = position[0] - listener[0], position[1] - listener[1]
    if abs(dx) + abs(dy) < 1e-6:
        return gain, gain
    pan = -math.sin(math.atan2(dy, dx))  # -1 left .. 1 right
    angle = (pan + 1) * math.pi / 4
    return gain * math.cos(angle) * math.sqrt(2), gain * math.sin(angle) * math.sqrt(2)


def render(voices: list[Voice], start: float, frames: int, rate: int = OUTPUT_RATE) -> numpy.ndarray:
    """Mixes ``frames`` output frames from timeline time ``start``; returns (frames, 2) float32."""
    out = numpy.zeros((frames, OUTPUT_CHANNELS), dtype=numpy.float32)
    end = start + frames / rate
    times = None
    for voice in voices:
        if voice.start >= end or (voice.end is not None and voice.end <= start):
            continue
        if times is None:
            times = start + numpy.arange(frames, dtype=numpy.float64) / rate
        local = times - voice.start
        active = local >= 0
        if voice.end is not None:
            active &= times < voice.end
        source = (voice.file_offset + local * voice.pitch) * voice.rate
        total = voice.samples.shape[0]
        if voice.loop_start >= 0:
            loop_end = voice.loop_end if voice.loop_end > voice.loop_start else total
            span = max(loop_end - voice.loop_start, 1)
            looped = source >= loop_end
            source = numpy.where(looped, voice.loop_start + numpy.mod(source - voice.loop_start, span), source)
        active &= (source >= 0) & (source < total - 1)
        if not active.any():
            continue
        position = source[active]
        index = position.astype(numpy.int64)
        fraction = (position - index).astype(numpy.float32)[:, None]
        chunk = voice.samples[index] * (1 - fraction) + voice.samples[index + 1] * fraction
        if voice.time_curve is not None:
            chunk = chunk * numpy.interp(local[active], *voice.time_curve).astype(numpy.float32)[:, None]
        if chunk.shape[1] == 1:
            out[active, 0] += chunk[:, 0] * voice.gain_left
            out[active, 1] += chunk[:, 0] * voice.gain_right
        else:
            out[active, 0] += chunk[:, 0] * voice.gain_left
            out[active, 1] += chunk[:, 1] * voice.gain_right
    return out


class MixerDevice(QIODevice):
    """Sequential QIODevice the sink pulls from; voices and time can change while it plays."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._voices: list[Voice] = []
        self._time = 0.0

    def set_voices(self, voices: list[Voice]) -> None:
        with self._lock:
            self._voices = voices

    def seek_time(self, seconds: float) -> None:
        with self._lock:
            self._time = max(seconds, 0.0)

    def isSequential(self) -> bool:
        return True

    def bytesAvailable(self) -> int:
        return OUTPUT_RATE * BYTES_PER_FRAME + super().bytesAvailable()

    def readData(self, maxlen: int) -> bytes:
        frames = maxlen // BYTES_PER_FRAME
        if frames <= 0:
            return b""
        with self._lock:
            voices, start = self._voices, self._time
            self._time += frames / OUTPUT_RATE
        mixed = render(voices, start, frames)
        return (numpy.clip(mixed, -1, 1) * 32767).astype("<i2").tobytes()

    def writeData(self, data) -> int:
        return 0

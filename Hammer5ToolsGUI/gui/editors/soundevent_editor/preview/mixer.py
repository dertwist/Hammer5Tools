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
SINC_HALF = 8  # taps each side; 16-tap Kaiser-windowed sinc keeps imaging and aliasing below ~-70 dB
SINC_TAPS = numpy.arange(-SINC_HALF + 1, SINC_HALF + 1)
KAISER_BETA = 8.0


def _sinc_weights(fraction: numpy.ndarray, cutoff: float) -> numpy.ndarray:
    """(n, taps) interpolation weights for sample positions ``base + fraction``; ``cutoff`` is relative to the source Nyquist."""
    offset = SINC_TAPS[None, :] - fraction[:, None]
    window = numpy.i0(KAISER_BETA * numpy.sqrt(numpy.clip(1 - (offset / SINC_HALF) ** 2, 0, 1))) / numpy.i0(KAISER_BETA)
    weights = cutoff * numpy.sinc(cutoff * offset) * window
    return (weights / weights.sum(axis=1, keepdims=True)).astype(numpy.float32)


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


def _smooth(value: int) -> int:
    """Smallest 2^a * 3^b * 5^c >= value."""
    best = 1 << max(value - 1, 0).bit_length()
    power5 = 1
    while power5 < best:
        power35 = power5
        while power35 < best:
            candidate = power35
            while candidate < value:
                candidate *= 2
            best = min(best, candidate)
            power35 *= 3
        power5 *= 5
    return best


def resample(samples: numpy.ndarray, rate: int, target: int) -> numpy.ndarray:
    """Band-limited FFT resampling of a whole decoded sound to the output rate."""
    if rate == target or len(samples) == 0:
        return samples
    # Silence tail so the circular FFT does not bleed the end into the start; padded to a whole number of
    # rate/gcd blocks so the output length is exact and the ratio does not drift.
    block = rate // math.gcd(rate, target)
    padded = _smooth(-(-(len(samples) + 4096) // block)) * block  # 5-smooth block count keeps both FFT sizes fast
    length = padded * target // rate
    spectrum = numpy.fft.rfft(samples, n=padded, axis=0)
    out = numpy.fft.irfft(spectrum, n=length, axis=0) * (length / padded)
    return out[:round(len(samples) * target / rate)].astype(numpy.float32)


def stereo_gains(gain: float, position, listener) -> tuple[float, float]:
    """Level-only stand-in for the game's binaural rendering; Source 2 faces +X with +Y on the left.

    The game sends a source at full gain to both ears and lets head shadow set the direction, so the near ear never
    goes above ``gain`` and the far ear drops to half (-6 dB) for a source straight to the side.
    """
    if position is None:
        return gain, gain
    dx, dy = position[0] - listener[0], position[1] - listener[1]
    if abs(dx) + abs(dy) < 1e-6:
        return gain, gain
    pan = -math.sin(math.atan2(dy, dx))  # -1 left .. 1 right
    return gain * (1 - 0.5 * max(pan, 0)), gain * (1 - 0.5 * max(-pan, 0))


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
        step = voice.pitch * voice.rate / rate  # source samples per output sample
        source = (voice.file_offset + local * voice.pitch) * voice.rate
        total = voice.samples.shape[0]
        looping = voice.loop_start >= 0
        if looping:
            loop_end = voice.loop_end if voice.loop_end > voice.loop_start else total
            span = max(loop_end - voice.loop_start, 1)
            looped = source >= loop_end
            source = numpy.where(looped, voice.loop_start + numpy.mod(source - voice.loop_start, span), source)
        active &= (source >= 0) & (source < total)
        if not active.any():
            continue
        position = source[active]
        index = numpy.floor(position).astype(numpy.int64)
        fraction = position - index
        if abs(step - 1) < 1e-9:
            # Pre-resampled to the output rate and unpitched: copy samples, rounding at most half a sample (~10 us).
            chunk = voice.samples[numpy.minimum(numpy.rint(position).astype(numpy.int64), total - 1)]
        else:
            taps = index[:, None] + SINC_TAPS[None, :]
            if looping:
                taps = numpy.where(taps >= loop_end, taps - span, taps)
            inside = (taps >= 0) & (taps < total)
            weights = _sinc_weights(fraction, min(1.0, 1.0 / step) * 0.97) * inside
            chunk = numpy.einsum("nt,ntc->nc", weights, voice.samples[numpy.clip(taps, 0, total - 1)])
        if voice.time_curve is not None:
            chunk = chunk * numpy.interp(local[active], *voice.time_curve).astype(numpy.float32)[:, None]
        if chunk.shape[1] == 1:
            out[active, 0] += chunk[:, 0] * voice.gain_left
            out[active, 1] += chunk[:, 0] * voice.gain_right
        else:
            out[active, 0] += chunk[:, 0] * voice.gain_left
            out[active, 1] += chunk[:, 1] * voice.gain_right
    return out


class MasterCompressor:
    """Peak compressor on the summed output, set like the game's final mix bus.

    The game glues its mix with a fast, high-ratio compressor (threshold -6 dBFS, 40:1, 3.125 dB soft knee,
    4 ms attack, 458 ms release, no makeup gain), so loud stacks are pulled down instead of clipping.
    Gain is computed per control block of ``BLOCK`` frames and interpolated per sample.
    """

    BLOCK = 32
    THRESHOLD_DB = -6.0
    RATIO = 40.0
    KNEE_DB = 3.125
    ATTACK = 0.004
    RELEASE = 0.458

    def __init__(self, rate: int = OUTPUT_RATE) -> None:
        step = self.BLOCK / rate
        self._attack = math.exp(-step / self.ATTACK)
        self._release = math.exp(-step / self.RELEASE)
        self._reduction_db = 0.0

    def reset(self) -> None:
        self._reduction_db = 0.0

    def _target(self, level_db: float) -> float:
        over = level_db - self.THRESHOLD_DB
        slope = 1.0 / self.RATIO - 1.0
        if 2 * over < -self.KNEE_DB:
            return 0.0
        if 2 * over <= self.KNEE_DB:
            return slope * (over + self.KNEE_DB / 2) ** 2 / (2 * self.KNEE_DB)
        return slope * over

    def process(self, mixed: numpy.ndarray) -> numpy.ndarray:
        """Compresses (frames, 2) float audio in place and returns it."""
        frames = mixed.shape[0]
        if frames == 0:
            return mixed
        blocks = -(-frames // self.BLOCK)
        peak = numpy.zeros(blocks * self.BLOCK, dtype=numpy.float32)
        peak[:frames] = numpy.abs(mixed).max(axis=1)
        levels = 20 * numpy.log10(numpy.maximum(peak.reshape(blocks, self.BLOCK).max(axis=1), 1e-9))
        gains_db = numpy.empty(blocks + 1)
        gains_db[0] = self._reduction_db
        state = self._reduction_db
        for index, level in enumerate(levels):
            target = self._target(float(level))
            coefficient = self._attack if target < state else self._release
            state = target + coefficient * (state - target)
            gains_db[index + 1] = state
        self._reduction_db = state
        if not gains_db.any():
            return mixed
        # Each block ramps from the previous block's gain to its own.
        positions = numpy.arange(frames) / self.BLOCK
        gain = 10 ** (numpy.interp(positions, numpy.arange(blocks + 1), gains_db) / 20)
        mixed *= gain.astype(numpy.float32)[:, None]
        return mixed


class MixerDevice(QIODevice):
    """Sequential QIODevice the sink pulls from; voices and time can change while it plays."""

    def __init__(self, parent=None, rate: int = OUTPUT_RATE) -> None:
        super().__init__(parent)
        self.rate = rate
        self._lock = threading.Lock()
        self._voices: list[Voice] = []
        self._time = 0.0
        self._compressor = MasterCompressor(rate)

    def set_voices(self, voices: list[Voice]) -> None:
        with self._lock:
            self._voices = voices

    def seek_time(self, seconds: float) -> None:
        with self._lock:
            self._time = max(seconds, 0.0)
            self._compressor.reset()

    def isSequential(self) -> bool:
        return True

    def bytesAvailable(self) -> int:
        return self.rate * BYTES_PER_FRAME + super().bytesAvailable()

    def readData(self, maxlen: int) -> bytes:
        frames = maxlen // BYTES_PER_FRAME
        if frames <= 0:
            return b""
        with self._lock:
            voices, start = self._voices, self._time
            self._time += frames / self.rate
        mixed = self._compressor.process(render(voices, start, frames, self.rate))
        return (numpy.clip(mixed, -1, 1) * 32767).astype("<i2").tobytes()

    def writeData(self, data) -> int:
        return 0

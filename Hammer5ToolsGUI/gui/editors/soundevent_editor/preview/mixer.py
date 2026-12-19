"""Pull-mode mixer: renders scheduled sound instances to 16-bit stereo for QAudioSink."""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass, replace

import numpy
from PySide6.QtCore import QIODevice

from gui.editors.soundevent_editor.levels import TruePeak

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


PHASES = 4096  # fractional positions per table; nearest phase is within 1/8192 sample (~-70 dB at 20 kHz)
_tables: dict[int, numpy.ndarray] = {}
_window: tuple[numpy.ndarray, numpy.ndarray] | None = None


def _polyphase(cutoff: float) -> numpy.ndarray:
    """(PHASES + 1, taps) weights for evenly spaced fractions; cached per cutoff rounded to 1/100."""
    key = round(cutoff * 100)
    table = _tables.get(key)
    if table is None:
        if len(_tables) > 64:
            _tables.clear()
        global _window
        if _window is None:
            # The Kaiser window only depends on the tap offsets, not the cutoff: build it once.
            offset = SINC_TAPS[None, :] - (numpy.arange(PHASES + 1) / PHASES)[:, None]
            _window = (offset, numpy.i0(KAISER_BETA * numpy.sqrt(numpy.clip(1 - (offset / SINC_HALF) ** 2, 0, 1))) / numpy.i0(KAISER_BETA))
        offset, window = _window
        weights = key / 100 * numpy.sinc(key / 100 * offset) * window
        table = _tables[key] = (weights / weights.sum(axis=1, keepdims=True)).astype(numpy.float32)
    return table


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


GAIN_RAMP = 0.02  # seconds over which a changed, added or removed voice gain glides instead of stepping
VOICE_FADE_OUT = 0.2  # a stopped voice fades out over this long, like the game's voice fade


def voice_key(voice: Voice) -> tuple:
    return voice.node, voice.start, voice.file_offset, voice.samples.shape[0]


def render(voices: list[Voice], start: float, frames: int, rate: int = OUTPUT_RATE,
           gains_from: dict | None = None) -> numpy.ndarray:
    """Mixes ``frames`` output frames from timeline time ``start``; returns (frames, 2) float32.

    With ``gains_from`` (voice key -> previous (left, right) gains), each voice glides from its previous gains over
    ``GAIN_RAMP``; a voice already sounding but missing there glides in from silence.
    """
    out = numpy.zeros((frames, OUTPUT_CHANNELS), dtype=numpy.float32)
    ramp = None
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
            weights = _polyphase(min(1.0, 1.0 / step) * 0.97)[numpy.rint(fraction * PHASES).astype(numpy.int64)]
            # A contiguous stereo pair read as one complex64 gathers both channels in a single 1-D lookup.
            frames_in = voice.samples
            paired = frames_in.shape[1] == 2 and frames_in.flags.c_contiguous and frames_in.dtype == numpy.float32
            if paired:
                frames_in = frames_in.view(numpy.complex64)[:, 0]
            chunk = numpy.zeros(len(index), dtype=numpy.complex64) if paired else numpy.zeros((len(index), frames_in.shape[1]), dtype=numpy.float32)
            low, high = index[0] + SINC_TAPS[0], index[-1] + SINC_TAPS[-1]
            wraps = looping and high >= loop_end
            for tap, offset in enumerate(SINC_TAPS):
                at = index + offset
                if wraps:
                    at = numpy.where(at >= loop_end, at - span, at)
                if low < 0 or high >= total or wraps:
                    w = weights[:, tap] * ((at >= 0) & (at < total))
                    at = numpy.clip(at, 0, total - 1)
                else:
                    w = weights[:, tap]
                chunk += w * frames_in[at] if paired else w[:, None] * frames_in[at]
            if paired:
                chunk = chunk.view(numpy.float32).reshape(-1, 2)
        if voice.time_curve is not None:
            chunk = chunk * numpy.interp(local[active], *voice.time_curve).astype(numpy.float32)[:, None]
        left, right = voice.gain_left, voice.gain_right
        if gains_from is not None:
            old = gains_from.get(voice_key(voice))
            if old is None and voice.start < start:
                old = (0.0, 0.0)
            if old is not None and old != (left, right):
                if ramp is None:
                    ramp = numpy.minimum(numpy.arange(frames, dtype=numpy.float32) / max(GAIN_RAMP * rate, 1), 1)
                glide = ramp[active]
                left = old[0] + (left - old[0]) * glide
                right = old[1] + (right - old[1]) * glide
        out[active, 0] += chunk[:, 0] * left
        out[active, 1] += chunk[:, -1] * right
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
        self.last_reduction_db = 0.0  # deepest gain reduction (<= 0 dB) in the last processed buffer

    def reset(self) -> None:
        self._reduction_db = 0.0
        self.last_reduction_db = 0.0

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
        self.last_reduction_db = float(gains_db.min())
        if not gains_db.any():
            return mixed
        # Each block ramps from the previous block's gain to its own.
        positions = numpy.arange(frames) / self.BLOCK
        gain = 10 ** (numpy.interp(positions, numpy.arange(blocks + 1), gains_db) / 20)
        mixed *= gain.astype(numpy.float32)[:, None]
        return mixed


class MixerDevice(QIODevice):
    """Sequential QIODevice the sink pulls from; voices and time can change while it plays.

    A worker thread mixes ahead into a small buffer, so the sink's pulls on the GUI thread only copy bytes and a slow
    repaint no longer starves the audio. Any change (voices, seek, stop fade) drops the audio mixed ahead and mixes
    again from the point the sink has reached, so changes are heard as quickly as before.
    """

    BLOCK = 1024  # frames mixed per worker step
    AHEAD = 0.1  # seconds the worker keeps mixed ahead of the sink

    def __init__(self, parent=None, rate: int = OUTPUT_RATE) -> None:
        super().__init__(parent)
        self.rate = rate
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._render_lock = threading.Lock()  # one mixer step at a time, in order
        self._voices: list[Voice] = []
        self._time = 0.0  # timeline time of the next frame to mix
        self._compressor = MasterCompressor(rate)
        self._applied: dict = {}  # voice key -> gains last mixed, so changes glide
        self._fade_left: int | None = None  # frames of stop fade remaining; None while playing
        self._previous: list[Voice] = []
        self._ahead = bytearray()  # mixed but not yet pulled by the sink
        # (start, end, true peak left, true peak right, gain reduction dB) per mixed block, read by the level meter.
        self._true_peak = TruePeak(OUTPUT_CHANNELS)
        self._levels: deque[tuple[float, float, float, float, float]] = deque(maxlen=512)
        self._epoch = 0  # bumped whenever mixed-ahead audio becomes stale
        self._running = True
        self._worker = threading.Thread(target=self._work, name="sound-preview-mixer", daemon=True)
        self._worker.start()

    def set_voices(self, voices: list[Voice], rewind: bool = True) -> None:
        """``rewind=False`` keeps the audio mixed ahead: for gain-only changes, which then glide in from the next block
        instead of re-mixing ~100 ms of every voice."""
        with self._lock:
            self._voices = voices
            if rewind:
                self._rewind()

    def seek_time(self, seconds: float) -> None:
        """Restarts at ``seconds``; voices already sounding there fade in instead of starting with a click."""
        with self._lock:
            self._time = max(seconds, 0.0)
            self._compressor.reset()
            self._applied = {}
            self._previous = []
            self._fade_left = None
            self._ahead.clear()
            self._levels.clear()
            self._true_peak.reset()
            self._epoch += 1
            self._wake.notify()

    def fade_out(self) -> float:
        """Starts the stop fade; returns how long it lasts, after which the device only yields silence."""
        with self._lock:
            self._rewind()
            self._fade_left = round(VOICE_FADE_OUT * self.rate)
        return VOICE_FADE_OUT

    def stop_worker(self) -> None:
        with self._lock:
            self._running = False
            self._wake.notify()
        self._worker.join(1.0)

    def _rewind(self) -> None:
        """Drops audio mixed ahead (lock held); the next mix starts where the sink is."""
        frames = len(self._ahead) // BYTES_PER_FRAME
        self._time -= frames / self.rate
        if self._fade_left is not None:
            self._fade_left = min(self._fade_left + frames, round(VOICE_FADE_OUT * self.rate))
        self._ahead.clear()
        while self._levels and self._levels[-1][0] >= self._time:
            self._levels.pop()
        self._epoch += 1
        self._wake.notify()

    def levels(self, start: float, end: float) -> tuple[float, float, float]:
        """True peak left, right (linear, before the final clip) and deepest gain reduction (dB) mixed in [start, end)."""
        left = right = reduction = 0.0
        with self._lock:
            for block_start, block_end, peak_left, peak_right, block_reduction in self._levels:
                if block_end > start and block_start < end:
                    left, right = max(left, peak_left), max(right, peak_right)
                    reduction = min(reduction, block_reduction)
        return left, right, reduction

    def _mix(self, frames: int, keep_ahead: bool) -> bytes | None:
        """Mixes the next ``frames``; caller holds ``_render_lock``. Returns None if a change made the block stale."""
        with self._lock:
            voices, start, applied, fade_left = self._voices, self._time, self._applied, self._fade_left
            previous, epoch = self._previous, self._epoch
        level = (0.0, 0.0, 0.0)
        if fade_left == 0:
            data = bytes(frames * BYTES_PER_FRAME)
            next_applied, next_fade = applied, 0
        else:
            current = {voice_key(voice) for voice in voices}
            # Voices that were just removed (muted, rescheduled) glide out instead of being cut.
            leaving = [replace(voice, gain_left=0.0, gain_right=0.0) for voice in previous if voice_key(voice) not in current]
            mixed = render(voices + leaving, start, frames, self.rate, applied)
            if fade_left is not None:
                total = VOICE_FADE_OUT * self.rate
                mixed *= numpy.clip((fade_left - numpy.arange(frames, dtype=numpy.float32)) / total, 0, 1)[:, None]
            mixed = self._compressor.process(mixed)
            peaks = self._true_peak.peaks(mixed)
            level = (float(peaks[0]), float(peaks[1]), self._compressor.last_reduction_db)
            data = (numpy.clip(mixed, -1, 1) * 32767).astype("<i2").tobytes()
            next_applied = {voice_key(voice): (voice.gain_left, voice.gain_right) for voice in voices}
            next_fade = None if fade_left is None else max(fade_left - frames, 0)
        with self._lock:
            if epoch != self._epoch:
                return None
            self._time = start + frames / self.rate
            self._applied, self._previous, self._fade_left = next_applied, voices, next_fade
            self._levels.append((start, self._time, *level))
            if keep_ahead:
                self._ahead += data
        return data

    def _work(self) -> None:
        target = round(self.AHEAD * self.rate) * BYTES_PER_FRAME
        while True:
            with self._lock:
                while self._running and len(self._ahead) >= target:
                    self._wake.wait()
                if not self._running:
                    return
            with self._render_lock:
                try:
                    self._mix(self.BLOCK, keep_ahead=True)
                except Exception:  # a bad voice must not kill the mixer thread; the pull path reports it
                    with self._lock:
                        self._wake.wait(0.05)

    def isSequential(self) -> bool:
        return True

    def bytesAvailable(self) -> int:
        return self.rate * BYTES_PER_FRAME + super().bytesAvailable()

    def readData(self, maxlen: int) -> bytes:
        wanted = (maxlen // BYTES_PER_FRAME) * BYTES_PER_FRAME
        if wanted <= 0:
            return b""
        out = self._take(wanted)
        if len(out) < wanted:
            # Not enough mixed ahead (just started or changed): wait for the worker's block, then mix the rest here.
            with self._render_lock:
                out += self._take(wanted - len(out))
                while len(out) < wanted:
                    # Block-sized steps keep the level meter's time resolution.
                    block = self._mix(min((wanted - len(out)) // BYTES_PER_FRAME, self.BLOCK), keep_ahead=False)
                    if block is not None:
                        out += block
        return out

    def _take(self, size: int) -> bytes:
        with self._lock:
            out = bytes(self._ahead[:size])
            del self._ahead[:size]
            self._wake.notify()
        return out

    def writeData(self, data) -> int:
        return 0

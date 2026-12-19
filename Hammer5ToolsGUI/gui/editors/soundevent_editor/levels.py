"""Level metering shared by the Audio player, the Wave editor and the preview output meter.

One model everywhere: true peak (4x oversampled), instant attack, release in dB per second,
peak hold then fall, and an over latch that only a real over (above full scale) sets.
"""

from __future__ import annotations

import math
import time

import numpy as np
from PySide6.QtCore import QObject, QTimer
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QWidget

FLOOR_DB = -60.0
RELEASE_DB_PER_S = 24.0  # bar fall-back, close to a PPM's 20 dB / 1.7 s
HOLD_S = 1.5
HOLD_FALL_DB_PER_S = 18.0
OVERSAMPLE = 4
_TAPS = 12  # per phase; 48 in total like the ITU-R BS.1770 true-peak filter


def _interpolator() -> np.ndarray:
    """(_TAPS, OVERSAMPLE) Kaiser-windowed sinc, one column per fractional position between two samples."""
    n = np.arange(OVERSAMPLE * _TAPS)
    centre = (len(n) - 1) / 2
    h = np.sinc((n - centre) / OVERSAMPLE) * np.kaiser(len(n), 7.0)
    phases = h.reshape(_TAPS, OVERSAMPLE).T
    phases = phases / phases.sum(axis=1, keepdims=True)  # unity DC gain per phase
    return np.ascontiguousarray(phases[:, ::-1].T, dtype=np.float32)  # oldest sample first, for sliding windows


_PHASES = _interpolator()


def _block_true_peaks(history_and_x: np.ndarray, block: int) -> np.ndarray:
    """Max |sample or interpolated value| per block of one channel; the input starts with _TAPS - 1 history samples."""
    x = history_and_x[_TAPS - 1:]
    count = -(-len(x) // block)
    padded = np.pad(history_and_x, (0, count * block - len(x)))
    windows = np.lib.stride_tricks.sliding_window_view(padded, _TAPS)
    out = np.abs(padded[_TAPS - 1:]).reshape(count, block).max(axis=1)
    step = block * max(1, 65536 // block)  # contiguous chunks keep the matrix product fast
    for i in range(0, count * block, step):
        y = (np.ascontiguousarray(windows[i:i + step]) @ _PHASES).reshape(-1, block * OVERSAMPLE)
        rows = slice(i // block, i // block + len(y))
        out[rows] = np.maximum(out[rows], np.maximum(y.max(axis=1), -y.min(axis=1)))
    return out


class TruePeak:
    """Streaming 4x oversampled peak detector; keeps the filter history across blocks."""

    def __init__(self, channels: int = 2) -> None:
        self._tail = np.zeros((_TAPS - 1, channels), np.float32)

    def reset(self) -> None:
        self._tail[:] = 0

    def peaks(self, block: np.ndarray) -> np.ndarray:
        """True peak of each channel over the block."""
        if not len(block):
            return np.zeros(self._tail.shape[1], np.float32)
        x = np.concatenate([self._tail, np.asarray(block, np.float32)])
        self._tail = x[len(x) - (_TAPS - 1):].copy()
        return np.array([_block_true_peaks(x[:, c], len(block))[0] for c in range(x.shape[1])], np.float32)


def block_true_peaks(samples: np.ndarray, rate: int, block_s: float = 0.005) -> tuple[np.ndarray, float]:
    """True peak of the loudest channel per short block of a whole (N, ch) buffer, and the block length in seconds."""
    samples = np.asarray(samples, np.float32).reshape(len(samples), -1)
    block = max(1, round(rate * block_s))
    history = np.zeros(_TAPS - 1, np.float32)
    # shortcut: the whole buffer on the calling thread (~0.12 s per stereo minute); move to a worker if music stalls.
    peaks = np.max([_block_true_peaks(np.concatenate([history, samples[:, c]]), block) for c in range(samples.shape[1])], axis=0)
    return peaks, block / rate


def span_peak(peaks: np.ndarray | None, block_s: float, start: float, end: float) -> float:
    """Highest block peak heard between two times, so nothing between two meter ticks is skipped."""
    if peaks is None or not len(peaks) or end <= start:
        return 0.0
    first = max(int(start / block_s), 0)
    last = min(int(math.ceil(end / block_s)), len(peaks))
    return float(peaks[first:last].max()) if last > first else 0.0


def to_db(linear: float) -> float:
    return 20 * math.log10(linear) if linear > 1e-6 else -120.0


def meter_fraction(db: float) -> float:
    """0 at the floor (-60 dBFS) .. 1 at 0 dBFS."""
    return min(max((db - FLOOR_DB) / -FLOOR_DB, 0.0), 1.0)


class MeterChannel:
    """Ballistics of one bar in real time (independent of the tick rate)."""

    def __init__(self) -> None:
        self.level_db = -120.0
        self.hold_db = -120.0
        self.max_db = -120.0  # highest peak since the last reset, shown as a number
        self.clipped = False
        self._hold_left = 0.0

    def update(self, peak: float, dt: float) -> None:
        db = to_db(peak)
        self.level_db = max(db, self.level_db - RELEASE_DB_PER_S * dt)
        if db >= self.hold_db:
            self.hold_db, self._hold_left = db, HOLD_S
        elif self._hold_left > 0:
            self._hold_left -= dt
        else:
            self.hold_db -= HOLD_FALL_DB_PER_S * dt
        self.max_db = max(self.max_db, db)
        self.clipped |= peak > 1.0

    @property
    def active(self) -> bool:
        return self.level_db > FLOOR_DB or self.hold_db > FLOOR_DB

    def reset_clip(self) -> None:
        self.clipped = False
        self.max_db = self.level_db


class LevelMeterWidget(QWidget):
    """Mono meter state for the file players: feed it true peaks; a click clears the over light."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.channel = MeterChannel()
        self.buffer_over = False  # the source itself exceeds full scale (it clips when written out)
        self._set_tip()

    def _set_tip(self) -> None:
        tip = "True-peak level (dBFS). The over light latches above 0 dBFS: click to clear."
        if self.buffer_over:
            tip += "\nThe audio exceeds full scale and will clip when saved."
        self.setToolTip(tip)

    def set_buffer_over(self, over: bool) -> None:
        self.buffer_over = over
        self._set_tip()
        self.update()

    @property
    def over(self) -> bool:
        return self.channel.clipped or self.buffer_over

    @property
    def active(self) -> bool:
        return self.channel.active

    def feed(self, peak: float, dt: float) -> None:
        self.channel.update(peak, dt)
        self.update()

    def reset(self) -> None:
        self.channel = MeterChannel()
        self.update()

    def mousePressEvent(self, event) -> None:
        self.channel.reset_clip()
        self.update()


class PlayerClock:
    """What a QMediaPlayer is playing now: position() only moves in ~85 ms steps, so anchor on each step and
    add the time since (measured against the device output: within about 10 ms, against up to 85 ms stale)."""

    def __init__(self, player: QMediaPlayer) -> None:
        self._player = player
        self._anchor = (0.0, time.monotonic())
        player.positionChanged.connect(lambda ms: setattr(self, "_anchor", (ms / 1000.0, time.monotonic())))

    def position(self) -> float:
        seconds, at = self._anchor
        if self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            return self._player.position() / 1000.0
        return seconds + min(time.monotonic() - at, 0.25)


class PlayerMeterFeed(QObject):
    """Drives a LevelMeterWidget from a QMediaPlayer and the samples it plays, at about 30 Hz."""

    def __init__(self, player: QMediaPlayer, meter: LevelMeterWidget, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._player, self._meter = player, meter
        self._clock = PlayerClock(player)
        self._peaks: np.ndarray | None = None
        self._block_s = 0.0
        self._last_position = 0.0
        self._last_tick = time.monotonic()
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)
        player.playbackStateChanged.connect(self._on_state)

    def set_samples(self, samples: np.ndarray | None, rate: int = 0) -> None:
        if samples is None or rate <= 0 or not len(samples):
            self._peaks = None
            self._meter.set_buffer_over(False)
        else:
            self._peaks, self._block_s = block_true_peaks(samples, rate)
            self._meter.set_buffer_over(float(np.abs(samples).max()) > 1.0)
        self._meter.reset()

    def _playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def _on_state(self, state) -> None:
        self._last_position = self._clock.position()
        self._last_tick = time.monotonic()
        self._timer.start()  # also after pause/stop, so the bar falls back instead of vanishing

    def _tick(self) -> None:
        now = time.monotonic()
        dt, self._last_tick = now - self._last_tick, now
        peak = 0.0
        if self._playing():
            position = self._clock.position()
            if position < self._last_position:  # looped or seeked back
                self._last_position = max(position - dt, 0.0)
            peak = span_peak(self._peaks, self._block_s, self._last_position, position)
            self._last_position = position
        self._meter.feed(peak, dt)
        if not self._playing() and not self._meter.active:
            self._timer.stop()

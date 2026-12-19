"""Level meter model shared by the Audio player, the Wave editor and the preview output meter."""
import math

import numpy
import pytest

from gui.editors.soundevent_editor.levels import (
    FLOOR_DB, HOLD_FALL_DB_PER_S, HOLD_S, RELEASE_DB_PER_S, MeterChannel, TruePeak, block_true_peaks,
    meter_fraction, span_peak, to_db,
)

RATE = 48000


def sine(db, frequency, seconds=1.0, phase=0.0):
    t = numpy.arange(int(RATE * seconds)) / RATE
    return (10 ** (db / 20) * numpy.sin(2 * numpy.pi * frequency * t + phase))[:, None].astype(numpy.float32)


def test_db_scale_maps_floor_to_zero_and_full_scale_to_one():
    assert to_db(1.0) == 0.0
    assert to_db(0.5) == pytest.approx(-6.02, abs=0.01)
    assert meter_fraction(0.0) == 1.0 and meter_fraction(FLOOR_DB) == 0.0 and meter_fraction(-30.0) == 0.5
    assert meter_fraction(6.0) == 1.0 and meter_fraction(-90.0) == 0.0


@pytest.mark.parametrize("db", [-6.0, -12.0, -20.0, -40.0])
def test_steady_sine_reads_its_level(db):
    peaks, _ = block_true_peaks(sine(db, 1000), RATE)
    assert to_db(peaks.max()) == pytest.approx(db, abs=0.05)


def test_true_peak_finds_the_peak_between_samples():
    # A quarter-rate sine at 45 degrees never lands on its crest: samples read -3 dB, the waveform reaches 0 dB.
    x = sine(0.0, RATE / 4, phase=math.pi / 4)
    assert to_db(float(numpy.abs(x).max())) == pytest.approx(-3.01, abs=0.01)
    assert to_db(float(TruePeak(1).peaks(x)[0])) == pytest.approx(0.0, abs=0.1)
    assert to_db(float(block_true_peaks(x, RATE)[0].max())) == pytest.approx(0.0, abs=0.1)


def test_streaming_true_peak_matches_the_whole_buffer():
    x = numpy.random.default_rng(1).standard_normal((24000, 2)).astype(numpy.float32) * 0.2
    whole, _ = block_true_peaks(x, RATE)
    detector = TruePeak(2)
    streamed = [detector.peaks(x[i:i + 240]).max() for i in range(0, len(x), 240)]
    numpy.testing.assert_allclose(streamed, whole, rtol=1e-6)


@pytest.mark.parametrize("burst_ms", [5, 10, 20])
def test_short_bursts_are_never_missed_between_ticks(burst_ms):
    peaks, block_s = block_true_peaks(numpy.zeros((RATE, 1), numpy.float32), RATE)
    for offset in numpy.arange(0.1, 0.9, 0.0021):  # burst position swept against the 40 ms ticks
        x = numpy.zeros((RATE, 1), numpy.float32)
        start = int(offset * RATE)
        x[start:start + int(burst_ms / 1000 * RATE)] = sine(-6.0, 1000, burst_ms / 1000 + 0.01)[:int(burst_ms / 1000 * RATE)]
        peaks, block_s = block_true_peaks(x, RATE)
        shown = max(span_peak(peaks, block_s, t, t + 0.04) for t in numpy.arange(0, 1, 0.04))
        assert to_db(shown) > -6.5


def test_channel_attacks_instantly_releases_at_its_rate_and_holds_the_peak():
    channel = MeterChannel()
    channel.update(0.5, 0.033)
    assert channel.level_db == pytest.approx(-6.02, abs=0.01)
    channel.update(0.0, 0.5)
    assert channel.level_db == pytest.approx(-6.02 - RELEASE_DB_PER_S * 0.5, abs=0.01)
    assert channel.hold_db == pytest.approx(-6.02, abs=0.01)  # still holding
    channel.update(0.0, HOLD_S)  # hold runs out
    channel.update(0.0, 1.0)
    assert channel.hold_db == pytest.approx(-6.02 - HOLD_FALL_DB_PER_S, abs=0.01)
    assert channel.max_db == pytest.approx(-6.02, abs=0.01)


def test_release_does_not_depend_on_the_tick_rate():
    readings = []
    for tick in (0.02, 0.04, 0.08):
        channel = MeterChannel()
        channel.update(0.5, tick)
        for _ in range(round(0.32 / tick)):
            channel.update(0.0, tick)
        readings.append(channel.level_db)
    assert max(readings) - min(readings) < 0.01


def test_over_latches_only_above_full_scale_until_cleared():
    channel = MeterChannel()
    channel.update(1.0, 0.033)
    assert not channel.clipped  # exactly full scale is not an over
    channel.update(1.01, 0.033)
    channel.update(0.1, 0.033)
    assert channel.clipped
    channel.reset_clip()
    assert not channel.clipped and channel.max_db == channel.level_db

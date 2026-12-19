"""Level math of the Preview Timeline output meter and the levels the mixer records for it."""
import numpy
import pytest

from gui.editors.soundevent_editor.preview.meter import (
    FLOOR_DB, HOLD_FALL_DB_PER_S, HOLD_S, RELEASE_DB_PER_S, MeterChannel, meter_fraction, to_db,
)
from gui.editors.soundevent_editor.preview.mixer import OUTPUT_RATE, MixerDevice, Voice


def test_db_scale_maps_floor_to_zero_and_full_scale_to_one():
    assert to_db(1.0) == 0.0
    assert to_db(0.5) == pytest.approx(-6.02, abs=0.01)
    assert meter_fraction(0.0) == 1.0 and meter_fraction(FLOOR_DB) == 0.0 and meter_fraction(-30.0) == 0.5
    assert meter_fraction(6.0) == 1.0 and meter_fraction(-90.0) == 0.0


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


def test_over_latches_until_cleared():
    channel = MeterChannel()
    channel.update(1.2, 0.033)
    channel.update(0.1, 0.033)
    assert channel.clipped
    channel.reset_clip()
    assert not channel.clipped and channel.max_db == channel.level_db


def test_mixer_records_post_compressor_peaks_and_reduction_by_time():
    device = MixerDevice()
    loud = numpy.full((OUTPUT_RATE * 2, 2), 2.0, dtype=numpy.float32)
    loud[:, 1] = 0.1
    device.set_voices([Voice(0.5, None, loud, OUTPUT_RATE, 0.0, 1.0, 1.0, 1.0, -1, -1, node=1)])
    device.seek_time(0.0)
    device.readData(OUTPUT_RATE * 4)  # one second
    device.stop_worker()

    silent = device.levels(0.0, 0.4)
    assert silent == (0.0, 0.0, 0.0)
    left, right, reduction = device.levels(0.9, 1.0)
    # +6 dBFS into the -6 dBFS, 40:1 compressor: held near the threshold, about 12 dB of reduction.
    assert 0.45 < left < 0.6 and right < 0.05
    assert -13.0 < reduction < -10.0

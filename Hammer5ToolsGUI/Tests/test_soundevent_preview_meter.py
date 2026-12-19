"""Levels the preview mixer records for the Preview Timeline output meter."""
import numpy

from gui.editors.soundevent_editor.preview.mixer import OUTPUT_RATE, MixerDevice, Voice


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

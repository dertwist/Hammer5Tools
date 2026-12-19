import numpy

from gui.editors.soundevent_editor.preview.mixer import MasterCompressor, Voice, render, resample, stereo_gains


def _voice(samples, **overrides):
    values = dict(start=0.0, end=None, samples=samples, rate=100, file_offset=0.0, pitch=1.0,
                  gain_left=1.0, gain_right=1.0, loop_start=-1, loop_end=0)
    values.update(overrides)
    return Voice(**values)


def test_render_places_voice_at_its_start_and_stops_at_the_file_end():
    ramp = numpy.linspace(0, 0.99, 100, dtype=numpy.float32)[:, None]
    out = render([_voice(ramp, start=0.5)], start=0.0, frames=200, rate=100)

    assert numpy.all(out[:50] == 0)
    assert numpy.allclose(out[50:149, 0], ramp[:99, 0])
    assert numpy.all(out[150:] == 0)


def test_render_wraps_loops_and_doubles_speed_with_pitch():
    ramp = numpy.arange(10, dtype=numpy.float32)[:, None] / 10
    looped = render([_voice(ramp, loop_start=5, loop_end=10)], start=0.0, frames=20, rate=100)
    assert numpy.isclose(looped[12, 0], 0.7)

    sine = numpy.sin(2 * numpy.pi * 5 * numpy.arange(1000) / 1000).astype(numpy.float32)[:, None]
    fast = render([_voice(sine, rate=1000, pitch=2.0)], start=0.0, frames=400, rate=1000)
    expected = numpy.sin(2 * numpy.pi * 10 * numpy.arange(400) / 1000)
    assert numpy.allclose(fast[20:380, 0], expected[20:380], atol=1e-3)


def test_resample_keeps_a_tone_band_limited_and_in_time():
    tone = numpy.sin(2 * numpy.pi * 15000 * numpy.arange(44100) / 44100).astype(numpy.float32)[:, None]
    out = resample(tone, 44100, 48000)
    expected = numpy.sin(2 * numpy.pi * 15000 * numpy.arange(48000) / 48000)

    assert out.shape == (48000, 1)
    assert numpy.max(numpy.abs(out[2000:-2000, 0] - expected[2000:-2000])) < 1e-3


def test_stereo_gains_pan_left_for_sources_on_positive_y():
    left, right = stereo_gains(1.0, (0, 100, 0), (0, 0, 0))

    assert (left, right) == (1.0, 0.5)
    assert stereo_gains(1.0, (100, 0, 0), (0, 0, 0)) == (1.0, 1.0)
    assert stereo_gains(0.5, None, (0, 0, 0)) == (0.5, 0.5)


def test_fft_sizes_are_5_smooth():
    from gui.editors.soundevent_editor.preview.mixer import _smooth

    assert [_smooth(value) for value in (1, 7, 11, 97, 1000, 1025)] == [1, 8, 12, 100, 1000, 1080]


def test_master_compressor_leaves_quiet_audio_and_pulls_loud_audio_below_full_scale():
    import numpy

    compressor = MasterCompressor()
    quiet = numpy.full((4800, 2), 0.25, dtype=numpy.float32)
    assert numpy.allclose(compressor.process(quiet.copy()), 0.25)

    loud = numpy.full((48000, 2), 2.0, dtype=numpy.float32)
    out = compressor.process(loud)
    # After the attack settles, a +6 dBFS signal sits close to the -6 dBFS threshold.
    assert out[-1, 0] < 0.55 and out[-1, 0] > 0.45


def test_pitched_voice_matches_direct_sinc_interpolation():
    import numpy

    from gui.editors.soundevent_editor.preview.mixer import SINC_TAPS, _sinc_weights

    rate = 48000
    tone = numpy.sin(2 * numpy.pi * 1000 * numpy.arange(rate) / rate).astype(numpy.float32)
    stereo = numpy.stack([tone, -tone], axis=1)
    pitch = 1.37
    out = render([Voice(0.0, None, stereo, rate, 0.0, pitch, 1.0, 1.0, -1, -1)], 0.1, 4800)

    position = (0.1 + numpy.arange(4800) / rate) * pitch * rate
    index = numpy.floor(position).astype(numpy.int64)
    weights = _sinc_weights(position - index, 0.97 / pitch)
    expected = (weights * tone[index[:, None] + SINC_TAPS[None, :]]).sum(axis=1)
    assert numpy.abs(out[:, 0] - expected).max() < 1e-3
    assert numpy.abs(out[:, 1] + expected).max() < 1e-3

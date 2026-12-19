import numpy

from gui.editors.soundevent_editor.preview.mixer import Voice, render, stereo_gains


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
    fast = render([_voice(ramp, pitch=2.0)], start=0.0, frames=4, rate=100)

    assert numpy.isclose(looped[12, 0], 0.7)
    assert numpy.allclose(fast[:, 0], [0.0, 0.2, 0.4, 0.6])


def test_stereo_gains_pan_left_for_sources_on_positive_y():
    left, right = stereo_gains(1.0, (0, 100, 0), (0, 0, 0))

    assert left > 0.99 and right < 0.01
    assert stereo_gains(0.5, None, (0, 0, 0)) == (0.5, 0.5)

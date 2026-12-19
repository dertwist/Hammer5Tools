"""The preview controller shows a schedule before its sounds are decoded, then builds voices from them."""
import threading
import time

import numpy
import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from core.bridge.core import DecodedSound
from gui.editors.soundevent_editor.preview.controller import PreviewController


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


class _Session:
    def __init__(self):
        self.release = threading.Event()
        self.decoded = []

    def schedule(self, request):
        return {
            "nodes": [{"event": request["event"], "id": 0}], "instances": [{
                "node": 0, "index": 0, "start": 0.0, "end": 1.0, "file": "sounds/a.vsnd", "fileOffset": 0.0, "pitch": 1.0,
                "volume": 1.0, "distanceGain": 1.0, "position": None, "track": 0,
            }],
            "markers": [], "missing": [], "diagnostics": [], "infinite": False, "computedUntil": 60.0,
        }

    def decode(self, path):
        self.release.wait(5)
        self.decoded.append(path)
        return DecodedSound(48000, numpy.zeros((48000, 1), numpy.float32), -1, 0)

    def close(self):
        pass


def _wait(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.005)
    return condition()


def test_schedule_shows_before_decoding_and_voices_follow(qt_app):
    controller = PreviewController(lambda: {})
    session = _Session()
    controller._session = session
    shown = []
    controller.schedule_changed.connect(shown.append)
    controller.event_name = "ev"
    controller.refresh()

    assert _wait(lambda: shown and shown[-1] is not None)
    assert controller._busy and not session.decoded and not controller._all_voices

    session.release.set()
    assert _wait(lambda: not controller._busy)
    assert session.decoded == ["sounds/a.vsnd"]
    assert len(controller._all_voices) == 1
    controller.shutdown()


def test_sound_cache_evicts_least_recent_but_keeps_what_the_schedule_needs():
    from gui.editors.soundevent_editor.preview.controller import _SoundCache

    def sound(frames):
        return DecodedSound(48000, numpy.zeros((frames, 1), numpy.float32), -1, 0)

    cache = _SoundCache(budget=3 * 4000)
    for name in "abc":
        cache.put(name, sound(1000))
    cache.touch(["a"])
    assert cache.put("d", sound(1000), keep={"b"}) == ["c"]
    assert "a" in cache and "b" in cache and "d" in cache and cache.size == 3 * 4000
    cache.put("e", None)
    assert cache.get("e") is None and "e" in cache


def test_position_is_what_is_heard_not_what_the_sink_consumed(qt_app):
    from gui.editors.soundevent_editor.preview.controller import OUTPUT_ENGINE_LATENCY
    from gui.editors.soundevent_editor.preview.mixer import BYTES_PER_FRAME

    class Sink:
        def processedUSecs(self):
            return 2_000_000

        def bufferSize(self):
            return 48000 * BYTES_PER_FRAME * 15 // 100

        def bytesFree(self):
            return 48000 * BYTES_PER_FRAME * 5 // 100  # 100 ms still queued

    controller = PreviewController(lambda: {})
    controller._play_origin, controller._sink = 1.0, Sink()
    assert controller._current_position() == pytest.approx(1.0 + 2.0 - 0.1 - OUTPUT_ENGINE_LATENCY)
    controller._sink = None
    controller.shutdown()

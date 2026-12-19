"""Drives the preview: asks Core for a schedule, decodes its sounds off the GUI thread and plays them."""

from __future__ import annotations

import json
import logging
import os
import random
from collections.abc import Callable

import numpy
from PySide6.QtCore import QIODevice, QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices

from gui.editors.soundevent_editor.preview.mixer import OUTPUT_CHANNELS, OUTPUT_RATE, MixerDevice, Voice, stereo_gains

logger = logging.getLogger(__name__)

HORIZON_STEP = 60.0
PEAK_BUCKET = 256


class _Relay(QObject):
    done = Signal(int, object)


class _Job(QRunnable):
    def __init__(self, work: Callable[[], object], generation: int, relay: _Relay) -> None:
        super().__init__()
        self._work, self._generation, self._relay = work, generation, relay

    def run(self) -> None:
        try:
            result = self._work()
        except Exception as error:  # reported to the strip instead of crashing the pool thread
            logger.exception("Sound event preview failed")
            result = error
        self._relay.done.emit(self._generation, result)


def _session_paths() -> dict:
    from gui.common import SoundEventEditor_path
    from gui.settings.common import addon_content_dir, addon_game_dir, get_cs2_path

    cs2 = get_cs2_path()
    game_dir = addon_game_dir()
    content_dir = addon_content_dir()
    return {
        "game_vpk": os.path.join(cs2, "game", "csgo", "pak01_dir.vpk") if cs2 else "",
        "game_roots": [str(game_dir)] if game_dir else [],
        "content_root": str(content_dir) if content_dir else "",
        "game_events_dir": os.path.join(SoundEventEditor_path, "soundevents_cache"),
    }


def _plain(value):
    """Document values may hold kv3 wrapper objects; Core only needs plain JSON."""
    return getattr(value, "value", str(value))


class PreviewController(QObject):
    """One controller feeds both timeline views, the strip and the position window."""

    schedule_changed = Signal(object)
    playhead_changed = Signal(float)
    playing_changed = Signal(bool)
    message_changed = Signal(str)
    listener_changed = Signal(object)

    def __init__(self, events_provider: Callable[[], dict], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._events_provider = events_provider
        self.event_name: str | None = None
        self.seed = 1
        self.listener = (0.0, 0.0, 0.0)
        self.schedule: dict | None = None
        self.position = 0.0
        self._horizon = HORIZON_STEP
        self._session = None
        self._sounds: dict[str, object] = {}
        self._peaks: dict[str, numpy.ndarray] = {}
        self._generation = 0
        self._busy = False
        self._play_when_ready = False
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._relay = _Relay(self)
        self._relay.done.connect(self._on_done)
        self._debounce = QTimer(self, singleShot=True, interval=150)
        self._debounce.timeout.connect(self.refresh)
        self._device = MixerDevice(self)
        self._device.open(QIODevice.OpenModeFlag.ReadOnly)
        self._sink: QAudioSink | None = None
        self._play_origin = 0.0
        self._tick = QTimer(self, interval=30)
        self._tick.timeout.connect(self._on_tick)

    # region requests
    def set_event(self, name: str | None) -> None:
        if name == self.event_name:
            return
        self.stop()
        self.event_name = name
        self._horizon = HORIZON_STEP
        self.refresh()

    def invalidate(self) -> None:
        """The edited document changed; re-simulate after typing settles."""
        self._debounce.start()

    def set_seed(self, seed: int) -> None:
        if seed != self.seed:
            self.seed = seed
            self.refresh()

    def reroll(self) -> int:
        self.set_seed(random.randint(1, 999_999))
        return self.seed

    def set_listener(self, position) -> None:
        self.listener = tuple(float(value) for value in position)
        self.listener_changed.emit(self.listener)
        self._debounce.start()

    def refresh(self) -> None:
        self._generation += 1
        if not self.event_name:
            self.schedule = None
            self._device.set_voices([])
            self.schedule_changed.emit(None)
            return
        events = json.loads(json.dumps(self._events_provider() or {}, default=_plain))
        request = {
            "event": self.event_name,
            "events": events,
            "seed": self.seed,
            "from": 0,
            "to": self._horizon,
            "listener": list(self.listener),
        }
        self._busy = True
        self._pool.start(_Job(lambda: self._simulate(request), self._generation, self._relay))

    def _simulate(self, request: dict) -> dict:
        """Runs on the pool's single thread: the session and the sound cache are only touched here."""
        if self._session is None:
            from core.bridge.core import CoreBridge

            self._session = CoreBridge.instance().create_sound_preview_session(**_session_paths())
        schedule = self._session.schedule(request)
        for instance in schedule["instances"]:
            path = instance["file"]
            if path not in self._sounds:
                try:
                    self._sounds[path] = self._session.decode(path)
                except Exception as error:
                    logger.warning("Cannot decode %s: %s", path, error)
                    self._sounds[path] = None
        return schedule

    def _on_done(self, generation: int, result) -> None:
        if generation != self._generation:
            return
        self._busy = False
        if isinstance(result, Exception):
            self.message_changed.emit(f"Preview unavailable: {result}")
            return
        self.schedule = result
        self._device.set_voices(self._voices(result))
        self.message_changed.emit(self._summary(result))
        self.schedule_changed.emit(result)
        if self._play_when_ready:
            self._play_when_ready = False
            self.play()
    # endregion

    # region schedule helpers
    def sound(self, path: str):
        return self._sounds.get(path)

    def peaks(self, path: str) -> numpy.ndarray | None:
        """Per-bucket (min, max) of the mono mix, PEAK_BUCKET source frames per bucket."""
        cached = self._peaks.get(path)
        if cached is None:
            sound = self._sounds.get(path)
            if sound is None:
                return None
            mono = sound.samples.mean(axis=1)
            count = max(len(mono) // PEAK_BUCKET, 1)
            blocks = numpy.resize(mono, count * PEAK_BUCKET).reshape(count, PEAK_BUCKET)
            cached = numpy.stack([blocks.min(axis=1), blocks.max(axis=1)], axis=1)
            self._peaks[path] = cached
        return cached

    def duration(self) -> float:
        if not self.schedule:
            return 0.0
        ends = [instance["end"] for instance in self.schedule["instances"] if instance["end"] is not None]
        if self.schedule["infinite"] or not ends:
            return float(self.schedule["computedUntil"])
        return max(ends)

    def _voices(self, schedule: dict) -> list[Voice]:
        nodes = {node["id"]: node for node in schedule["nodes"]}
        voices = []
        for instance in schedule["instances"]:
            sound = self._sounds.get(instance["file"])
            if sound is None or sound.samples.size == 0:
                continue
            node = nodes.get(instance["node"], {})
            curve = node.get("curves", {}).get("time_volume_mapping_curve") if node.get("useTimeCurve") else None
            time_curve = None
            if curve:
                points = numpy.asarray(curve, dtype=numpy.float64)
                time_curve = (points[:, 0], points[:, 1])
            left, right = stereo_gains(instance["volume"] * instance["distanceGain"], instance["position"], self.listener)
            voices.append(Voice(
                instance["start"], instance["end"], sound.samples, sound.sample_rate, instance["fileOffset"],
                instance["pitch"], left, right, sound.loop_start, sound.loop_end, time_curve,
            ))
        return voices

    def _summary(self, schedule: dict) -> str:
        notes = list(schedule.get("diagnostics", []))
        missing = schedule.get("missing", [])
        if missing:
            notes.insert(0, f"{len(missing)} sound file(s) not found: {', '.join(missing[:3])}")
        approximate = [node["event"] for node in schedule["nodes"] if node.get("approximate")]
        if approximate:
            notes.append(f"Approximate preview for non-csgo_mega type: {', '.join(approximate[:3])}")
        return "; ".join(notes)
    # endregion

    # region transport
    @property
    def playing(self) -> bool:
        return self._sink is not None and self._sink.state() == QAudio.State.ActiveState

    def play(self) -> None:
        if self.schedule is None or self._busy:
            self._play_when_ready = True
            if not self._busy:
                self.refresh()
            return
        if self.duration() and not self.schedule["infinite"] and self.position >= self.duration():
            self.position = 0.0
        self._start_sink()

    def pause(self) -> None:
        if self.playing:
            self.position = self._current_position()
        self._stop_sink()

    def stop(self) -> None:
        self._play_when_ready = False
        self._stop_sink()
        self.seek(0.0)

    def toggle(self) -> None:
        self.pause() if self.playing else self.play()

    def seek(self, seconds: float) -> None:
        was_playing = self.playing
        self._stop_sink()
        self.position = max(seconds, 0.0)
        self.playhead_changed.emit(self.position)
        if was_playing:
            self._start_sink()

    def _start_sink(self) -> None:
        if self._sink is None:
            audio_format = QAudioFormat()
            audio_format.setSampleRate(OUTPUT_RATE)
            audio_format.setChannelCount(OUTPUT_CHANNELS)
            audio_format.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            self._sink = QAudioSink(QMediaDevices.defaultAudioOutput(), audio_format, self)
            self._sink.setBufferSize(2048 * 4)
        self._device.seek_time(self.position)
        self._play_origin = self.position
        self._sink.start(self._device)
        self._tick.start()
        self.playing_changed.emit(True)

    def _stop_sink(self) -> None:
        self._tick.stop()
        if self._sink is not None and self._sink.state() != QAudio.State.StoppedState:
            self._sink.stop()
            self.playing_changed.emit(False)

    def _current_position(self) -> float:
        return self._play_origin + (self._sink.processedUSecs() / 1e6 if self._sink else 0.0)

    def _on_tick(self) -> None:
        self.position = self._current_position()
        self.playhead_changed.emit(self.position)
        if not self.schedule:
            return
        if not self.schedule["infinite"] and self.position > self.duration() + 0.25:
            self.stop()
        elif self.schedule["infinite"] and not self._busy and self.position > self.schedule["computedUntil"] - 10:
            self._horizon = self.schedule["computedUntil"] + HORIZON_STEP
            self.refresh()
    # endregion

    def shutdown(self) -> None:
        """Stops audio and waits for the pool before the editor is destroyed."""
        self._stop_sink()
        self._generation += 1
        self._pool.waitForDone(5000)
        if self._session is not None:
            self._session.close()
            self._session = None

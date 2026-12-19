"""Drives the preview: asks Core for a schedule, decodes its sounds off the GUI thread and plays them."""

from __future__ import annotations

import json
import logging
import os
import random
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import replace

import numpy
from PySide6.QtCore import QIODevice, QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices

from gui.editors.soundevent_editor.preview.mixer import (
    BYTES_PER_FRAME,
    OUTPUT_CHANNELS,
    OUTPUT_RATE,
    MixerDevice,
    Voice,
    resample,
    stereo_gains,
    voice_key,
)

logger = logging.getLogger(__name__)

HORIZON_STEP = 60.0
PEAK_BUCKET = 256
SOUND_CACHE_BYTES = 384 * 1024 * 1024  # decoded, resampled sounds kept for replay



def _output_format():
    """Default output device and a 16-bit stereo format at its own rate, so Windows does not resample again."""
    device = QMediaDevices.defaultAudioOutput()
    audio_format = QAudioFormat()
    audio_format.setSampleRate(device.preferredFormat().sampleRate() or OUTPUT_RATE)
    audio_format.setChannelCount(OUTPUT_CHANNELS)
    audio_format.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    if not device.isFormatSupported(audio_format):
        audio_format.setSampleRate(OUTPUT_RATE)
    return device, audio_format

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


def _describe_error(error: Exception) -> str:
    text = str(error) or type(error).__name__
    if "h5t_sound" in text and "not found" in text:
        return "Preview unavailable: Hammer5Tools.Core is out of date.\nRebuild it (makefile.py --build-libs) and restart."
    return f"Preview unavailable:\n{text}"


class _SoundCache:
    """Decoded sounds, least recently used first out once they pass ``budget`` bytes (None marks unreadable files)."""

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self.size = 0
        self._items: OrderedDict[str, object] = OrderedDict()
        self._lock = threading.Lock()

    def __contains__(self, path: str) -> bool:
        return path in self._items

    def get(self, path: str):
        return self._items.get(path)

    def put(self, path: str, sound, keep=()) -> list[str]:
        """Stores ``sound`` and returns the paths evicted to stay in budget; paths in ``keep`` are never evicted."""
        with self._lock:
            old = self._items.pop(path, None)
            self.size -= _nbytes(old)
            self._items[path] = sound
            self.size += _nbytes(sound)
            evicted = []
            for candidate in list(self._items):
                if self.size <= self.budget:
                    break
                if candidate != path and candidate not in keep:
                    self.size -= _nbytes(self._items.pop(candidate))
                    evicted.append(candidate)
            return evicted

    def touch(self, paths) -> None:
        with self._lock:
            for path in paths:
                if path in self._items:
                    self._items.move_to_end(path)


def _nbytes(sound) -> int:
    return 0 if sound is None else sound.samples.nbytes


# The Windows shared-mode audio engine holds about one 10 ms period after the sink's buffer
# (measured on the output with loopback capture: 14 ms here); device and driver delay come on top.
OUTPUT_ENGINE_LATENCY = 0.010


class PreviewController(QObject):
    """One controller feeds both timeline views, the strip and the position window."""

    schedule_changed = Signal(object)
    playhead_changed = Signal(float)
    playing_changed = Signal(bool)
    message_changed = Signal(str)
    listener_changed = Signal(object)
    seed_changed = Signal(int)

    def __init__(self, events_provider: Callable[[], dict], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._events_provider = events_provider
        self.event_name: str | None = None
        self.seed = 1
        self.listener = (0.0, 0.0, 0.0)
        self.schedule: dict | None = None
        self.error: str | None = None  # why the last simulation failed; the timeline shows it
        self.position = 0.0
        self.reroll_on_play = False
        self.muted: set[int] = set()
        self.soloed: set[int] = set()
        self._all_voices: list[Voice] = []
        self._horizon = HORIZON_STEP
        self._session = None
        self._sounds = _SoundCache(SOUND_CACHE_BYTES)
        self._peaks: dict[str, numpy.ndarray] = {}
        self._generation = 0
        self._busy = False
        self._play_when_ready = False
        self._rerolled = False
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._relay = _Relay(self)
        self._relay.done.connect(self._on_done)
        self._debounce = QTimer(self, singleShot=True, interval=150)
        self._debounce.timeout.connect(self.refresh)
        # While the listener is dragged: re-simulate at most ~30 times a second, always for the latest position.
        self.listener_dragging = False
        self._listener_timer = QTimer(self, singleShot=True, interval=33)
        self._listener_timer.timeout.connect(self._refresh_for_listener)
        self._events_json: str | None = None  # the document as JSON from the last full refresh
        self._audio_device, self._audio_format = _output_format()
        self._device = MixerDevice(self, self._audio_format.sampleRate())
        self._device.open(QIODevice.OpenModeFlag.ReadOnly)
        # Mount the game archives now, while the user is still reading the event, not on the first play.
        self._pool.start(_Job(lambda: self._open_session(), -1, self._relay))
        self._sink: QAudioSink | None = None
        self._fading = False
        self._play_origin = 0.0
        self._tick = QTimer(self, interval=30)
        self._tick.timeout.connect(self._on_tick)

    # region requests
    def set_event(self, name: str | None) -> None:
        if name == self.event_name:
            return
        self.stop()
        self.event_name = name
        self.muted.clear()
        self.soloed.clear()
        self._horizon = HORIZON_STEP
        self.refresh()

    def audition(self, name: str) -> None:
        """Plays any event by name from the start with the local simulation; it becomes the previewed event."""
        self.set_event(name)
        self.stop()
        self.play()

    def invalidate(self) -> None:
        """The edited document changed; re-simulate after typing settles."""
        self._debounce.start()

    def set_seed(self, seed: int) -> None:
        if seed != self.seed:
            self.seed = seed
            self.seed_changed.emit(seed)
            self.refresh()

    def reroll(self) -> int:
        self.seed = random.randint(1, 999_999)
        self.seed_changed.emit(self.seed)
        self.refresh()
        return self.seed

    def set_listener(self, position, dragging: bool = False) -> None:
        """Moves the listener; pans follow at once, distances follow the re-simulation."""
        self.listener = tuple(float(value) for value in position)
        self.listener_dragging = dragging
        self.listener_changed.emit(self.listener)
        if self.schedule is not None:
            self._all_voices = self._voices(self.schedule)
            self._apply_lane_flags(rewind=False)
        if dragging:
            if not self._listener_timer.isActive():
                self._listener_timer.start()
        else:
            self._listener_timer.stop()
            self._debounce.start()

    def _refresh_for_listener(self) -> None:
        if self._busy:
            self._listener_timer.start()  # the latest position goes out once the running job is done
        elif self.listener_dragging:
            self.refresh(reuse_events=True)

    def refresh(self, reuse_events: bool = False) -> None:
        self._generation += 1
        self.error = None
        if not self.event_name:
            self.schedule = None
            self._all_voices = []
            self._device.set_voices([])
            self.schedule_changed.emit(None)
            return
        if self._events_json is None or not reuse_events:
            self._events_json = json.dumps(self._events_provider() or {}, default=_plain, separators=(",", ":"))
        request = {
            "event": self.event_name,
            "events": self._events_json,
            "seed": self.seed,
            "from": 0,
            "to": self._horizon,
            "listener": list(self.listener),
        }
        self._busy = True
        self._pool.start(_Job(lambda: self._simulate(request), self._generation, self._relay))

    def _open_session(self) -> None:
        if self._session is None:
            from core.bridge.core import CoreBridge

            self._session = CoreBridge.instance().create_sound_preview_session(**_session_paths())

    def _simulate(self, request: dict) -> tuple[str, dict]:
        """Runs on the pool's single thread: the session and the sound cache are only touched there.

        Scheduling only reads file lengths, so the timeline appears at once; the sounds are decoded by a second job.
        """
        self._open_session()
        return "schedule", self._session.schedule(request)

    def _decode(self, schedule: dict) -> tuple[str, dict]:
        unreadable = []
        needed = {instance["file"] for instance in schedule["instances"]}
        self._sounds.touch(needed)
        for instance in schedule["instances"]:
            path = instance["file"]
            if path not in self._sounds:
                try:
                    sound = self._session.decode(path)
                    if sound is not None and sound.sample_rate != self._device.rate:
                        scale = self._device.rate / sound.sample_rate
                        sound = replace(
                            sound, sample_rate=self._device.rate, samples=resample(sound.samples, sound.sample_rate, self._device.rate),
                            loop_start=round(sound.loop_start * scale) if sound.loop_start >= 0 else sound.loop_start,
                            loop_end=round(sound.loop_end * scale),
                        )
                    for evicted in self._sounds.put(path, sound, keep=needed):
                        self._peaks.pop(evicted, None)
                    self.peaks(path)  # off the GUI thread; the first paint would otherwise compute it
                except Exception as error:
                    logger.warning("Cannot decode %s: %s", path, error)
                    self._sounds.put(path, None)
            if self._sounds.get(path) is None and path not in unreadable:
                unreadable.append(path)
        schedule["unreadable"] = unreadable
        return "decoded", schedule

    def _on_done(self, generation: int, result) -> None:
        if generation != self._generation:
            return
        if isinstance(result, Exception):
            self._busy = False
            self.error = _describe_error(result)
            self.schedule = None
            self.message_changed.emit("")
            self.schedule_changed.emit(None)
            return
        stage, result = result
        if stage == "schedule" and any(instance["file"] not in self._sounds for instance in result["instances"]):
            # Show the timeline now; audio follows once the new files are decoded.
            self.schedule = result
            self.schedule_changed.emit(result)
            self._pool.start(_Job(lambda: self._decode(result), generation, self._relay))
            return
        self._busy = False
        if stage == "schedule":
            self._sounds.touch({instance["file"] for instance in result["instances"]})
            result["unreadable"] = [path for path in dict.fromkeys(i["file"] for i in result["instances"]) if self._sounds.get(path) is None]
        self.schedule = result
        before = {voice_key(voice) for voice in self._all_voices}
        self._all_voices = self._voices(result)
        # A listener move only changes gains; re-mixing ahead for it would stall the drag.
        self._apply_lane_flags(rewind=not self.listener_dragging or before != {voice_key(v) for v in self._all_voices})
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

    def toggle_lane(self, node: int, solo: bool) -> None:
        """Mute or solo a lane; only changes what is heard, not the schedule."""
        flags = self.soloed if solo else self.muted
        flags.symmetric_difference_update({node})
        self._apply_lane_flags()
        self.schedule_changed.emit(self.schedule)

    def audible(self, node: int) -> bool:
        return node not in self.muted and (not self.soloed or node in self.soloed)

    def _apply_lane_flags(self, rewind: bool = True) -> None:
        self._device.set_voices([voice for voice in self._all_voices if self.audible(voice.node)], rewind)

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
                instance["pitch"], left, right, sound.loop_start, sound.loop_end, time_curve, instance["node"],
            ))
        return voices

    def _summary(self, schedule: dict) -> str:
        notes = list(schedule.get("diagnostics", []))
        missing = schedule.get("missing", [])
        if missing:
            notes.insert(0, f"{len(missing)} sound file(s) not found: {', '.join(missing[:3])}")
        unreadable = [path for path in schedule.get("unreadable", []) if path not in missing]
        if unreadable:
            notes.insert(0, f"{len(unreadable)} sound file(s) could not be read: {', '.join(unreadable[:3])}")
        approximate = [node["event"] for node in schedule["nodes"] if node.get("approximate")]
        if approximate:
            notes.append(f"Approximate preview for non-csgo_mega type: {', '.join(approximate[:3])}")
        return "; ".join(notes)
    # endregion

    # region transport
    @property
    def playing(self) -> bool:
        return self._sink is not None and self._sink.state() == QAudio.State.ActiveState and not self._fading

    def play(self) -> None:
        if self.schedule is None or self._busy:
            self._play_when_ready = True
            if not self._busy:
                self.refresh()
            return
        if self.duration() and not self.schedule["infinite"] and self.position >= self.duration():
            self.position = 0.0
        if self.reroll_on_play and self.position == 0.0 and not self._rerolled:
            # A new seed means a new schedule; play once it arrives.
            self._rerolled = True
            self._play_when_ready = True
            self.reroll()
            return
        self._rerolled = False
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
        self._stop_sink(fade=not was_playing)
        self.position = max(seconds, 0.0)
        self.playhead_changed.emit(self.position)
        if was_playing:
            self._start_sink()

    def _start_sink(self) -> None:
        if self._sink is None:
            self._sink = QAudioSink(self._audio_device, self._audio_format, self)
            # ~150 ms: the mixer runs on the GUI thread, so a short buffer underruns on every repaint stall.
            self._sink.setBufferSize(self._device.rate * BYTES_PER_FRAME * 15 // 100)
        self._fading = False
        self._device.seek_time(self.position)
        self._play_origin = self.position
        self._sink.start(self._device)
        self._tick.start()
        self.playing_changed.emit(True)

    def _stop_sink(self, fade: bool = True) -> None:
        """Stops playback; with ``fade`` the voices fade out first and the sink stops once that has been heard."""
        self._tick.stop()
        if self._sink is None or self._sink.state() == QAudio.State.StoppedState or self._fading:
            return
        if not fade:
            self._sink.stop()
            self.playing_changed.emit(False)
            return
        self._fading = True
        delay = self._device.fade_out() + self._sink.bufferSize() / (self._device.rate * BYTES_PER_FRAME) + 0.05
        QTimer.singleShot(round(delay * 1000), self, self._finish_fade)
        self.playing_changed.emit(False)

    def _finish_fade(self) -> None:
        if self._fading and self._sink is not None:
            self._fading = False
            self._sink.stop()

    def output_levels(self, start: float, end: float) -> tuple[float, float, float]:
        """Peak left/right and compressor gain reduction of the output heard between two timeline times."""
        return self._device.levels(start, end)

    def _current_position(self) -> float:
        """Timeline time being heard: what the sink consumed, minus what still waits in its buffer and the mixer."""
        if self._sink is None:
            return self._play_origin
        queued = (self._sink.bufferSize() - self._sink.bytesFree()) / (self._device.rate * BYTES_PER_FRAME)
        heard = self._sink.processedUSecs() / 1e6 - queued - OUTPUT_ENGINE_LATENCY
        return self._play_origin + max(heard, 0.0)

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
        self._stop_sink(fade=False)
        self._device.stop_worker()
        self._generation += 1
        self._pool.waitForDone(5000)
        if self._session is not None:
            self._session.close()
            self._session = None

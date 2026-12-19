"""QPainter timeline of a scheduled sound event: one lane per event in the played tree."""

from __future__ import annotations

import math

import numpy
from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from gui.editors.soundevent_editor.preview.controller import PEAK_BUCKET, PreviewController
from gui.styles import theme

RULER_HEIGHT = 18
LABEL_WIDTH = 170


def _lane_colors() -> list[QColor]:
    active = theme.get_theme()
    return [QColor(active.accent), QColor(active.success), QColor(active.warning), QColor(active.selection)]


def _nice_step(span: float, pixels: float) -> float:
    """Ruler step giving at least ~70 px between labels."""
    raw = span * 70 / max(pixels, 1)
    magnitude = 10 ** math.floor(math.log10(max(raw, 1e-6)))
    for factor in (1, 2, 5, 10):
        if factor * magnitude >= raw:
            return factor * magnitude
    return 10 * magnitude


class TimelineView(QWidget):
    """Full view: ruler, labelled lanes with waveforms, zoom and pan. Compact view: thin lanes, first cycle."""

    seek_requested = Signal(float)

    def __init__(self, controller: PreviewController, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._compact = compact
        self._view_start = 0.0
        self._view_end = 10.0
        self._user_zoomed = False
        self._pan_anchor: tuple[float, float, float] | None = None
        self.setMouseTracking(not compact)
        self.setMinimumHeight(36 if compact else 120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setToolTip("Click to seek" if compact else "Click to seek, wheel to zoom, middle-drag to pan, double-click to fit, Space to play")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        controller.schedule_changed.connect(self._on_schedule)
        controller.playhead_changed.connect(self._on_playhead)
        self.seek_requested.connect(controller.seek)

    # region view range
    def _on_schedule(self, schedule) -> None:
        if not self._user_zoomed:
            self._view_start, self._view_end = 0.0, self._fit_end(schedule)
        self.update()

    def _fit_end(self, schedule) -> float:
        if not schedule or not schedule["instances"]:
            return 10.0
        if not schedule["infinite"]:
            return max(self._controller.duration() * 1.05, 0.5)
        # Infinite: fit the first cycle, i.e. until every lane has started and finished its first play.
        first_end: dict[int, float] = {}
        for instance in schedule["instances"]:
            if instance["node"] not in first_end:
                end = instance["end"] if instance["end"] is not None else instance["start"] + 5
                first_end[instance["node"]] = end
        return max(max(first_end.values()) * 1.1, 2.0)

    def _on_playhead(self, seconds: float) -> None:
        if not self._compact and not self._user_zoomed and seconds > self._view_end:
            span = self._view_end - self._view_start
            self._view_start, self._view_end = seconds - span * 0.1, seconds + span * 0.9
        self.update()

    def _track_rect(self) -> QRectF:
        left = 0 if self._compact else LABEL_WIDTH
        top = 0 if self._compact else RULER_HEIGHT
        return QRectF(left, top, max(self.width() - left, 1), max(self.height() - top, 1))

    def _x(self, seconds: float, track: QRectF) -> float:
        return track.left() + (seconds - self._view_start) / (self._view_end - self._view_start) * track.width()

    def _time(self, x: float, track: QRectF) -> float:
        return self._view_start + (x - track.left()) / track.width() * (self._view_end - self._view_start)
    # endregion

    # region painting
    def paintEvent(self, event) -> None:
        active = theme.get_theme()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(active.surface_input))
        schedule = self._controller.schedule
        track = self._track_rect()
        if not schedule:
            painter.setPen(QColor(active.text_muted))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Select an event to preview" if not self._controller.event_name else "Simulating...")
            return

        nodes = schedule["nodes"]
        lane_height = track.height() / max(len(nodes), 1)
        if not self._compact:
            lane_height = min(max(lane_height, 26), 64)
            self._paint_ruler(painter, track, active)
        colors = _lane_colors()
        row_of = {node["id"]: row for row, node in enumerate(nodes)}
        for row, node in enumerate(nodes):
            lane = QRectF(track.left(), track.top() + row * lane_height, track.width(), lane_height)
            if row % 2:
                painter.fillRect(lane, QColor(active.surface))
            if not self._compact:
                self._paint_label(painter, node, QRectF(0, lane.top(), LABEL_WIDTH, lane_height), active)
        painter.setClipRect(track)
        for instance in schedule["instances"]:
            row = row_of.get(instance["node"], 0)
            lane = QRectF(track.left(), track.top() + row * lane_height, track.width(), lane_height)
            self._paint_instance(painter, instance, lane, track, colors[row % len(colors)])
        self._paint_markers(painter, schedule, row_of, lane_height, track, active)
        playhead = self._x(self._controller.position, track)
        painter.setPen(QPen(QColor(active.error), 1.5))
        painter.drawLine(QLineF(playhead, track.top(), playhead, track.bottom()))
        painter.setClipping(False)
        if not self._compact:
            painter.setPen(QColor(active.border))
            painter.drawLine(QLineF(LABEL_WIDTH - 0.5, 0, LABEL_WIDTH - 0.5, self.height()))

    def _paint_ruler(self, painter: QPainter, track: QRectF, active) -> None:
        painter.fillRect(QRectF(0, 0, self.width(), RULER_HEIGHT), QColor(active.surface_raised))
        painter.setPen(QColor(active.text_muted))
        step = _nice_step(self._view_end - self._view_start, track.width())
        tick = math.floor(self._view_start / step) * step
        while tick <= self._view_end:
            x = self._x(tick, track)
            if x >= track.left():
                painter.drawLine(QLineF(x, RULER_HEIGHT - 5, x, RULER_HEIGHT))
                painter.drawText(QPointF(x + 3, RULER_HEIGHT - 6), f"{tick:g}s")
            tick += step

    def _paint_label(self, painter: QPainter, node: dict, rect: QRectF, active) -> None:
        depth = 0
        parent = node["parent"]
        nodes = self._controller.schedule["nodes"]
        while parent >= 0 and depth < 8:
            depth += 1
            parent = nodes[parent]["parent"]
        painter.setPen(QColor(active.error if node["missing"] else active.text))
        text_rect = rect.adjusted(6 + depth * 10, 0, -4, 0)
        name = painter.fontMetrics().elidedText(node["event"], Qt.TextElideMode.ElideMiddle, int(text_rect.width()))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)
        if node["approximate"]:
            painter.setPen(QColor(active.warning))
            painter.drawText(rect.adjusted(0, 0, -4, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, "~")

    def _paint_instance(self, painter: QPainter, instance: dict, lane: QRectF, track: QRectF, color: QColor) -> None:
        end = instance["end"] if instance["end"] is not None else self._view_end + 1
        left, right = self._x(instance["start"], track), self._x(end, track)
        if right < track.left() or left > track.right():
            return
        inset = 1 if self._compact else 3
        block = QRectF(left, lane.top() + inset, max(right - left, 1.5), lane.height() - inset * 2)
        fill = QColor(color)
        fill.setAlphaF(0.28 * max(min(instance["volume"] * instance["distanceGain"], 1.0), 0.25))
        painter.fillRect(block, fill)
        if not self._compact and block.width() > 6:
            self._paint_wave(painter, instance, block, track, color)
        painter.setPen(QPen(color, 1))
        painter.drawLine(QLineF(block.left(), block.top(), block.left(), block.bottom()))

    def _paint_wave(self, painter: QPainter, instance: dict, block: QRectF, track: QRectF, color: QColor) -> None:
        peaks = self._controller.peaks(instance["file"])
        sound = self._controller.sound(instance["file"])
        if peaks is None or sound is None:
            return
        x0 = int(max(block.left(), track.left()))
        x1 = int(min(block.right(), track.right()))
        if x1 <= x0:
            return
        columns = numpy.arange(x0, x1, dtype=numpy.float64)
        local = self._view_start + (columns - track.left()) / track.width() * (self._view_end - self._view_start) - instance["start"]
        frames = (instance["fileOffset"] + local * instance["pitch"]) * sound.sample_rate
        if sound.loop_start >= 0:
            loop_end = sound.loop_end if sound.loop_end > sound.loop_start else len(sound.samples)
            span = max(loop_end - sound.loop_start, 1)
            frames = numpy.where(frames >= loop_end, sound.loop_start + numpy.mod(frames - sound.loop_start, span), frames)
        buckets = (frames / PEAK_BUCKET).astype(numpy.int64)
        valid = (buckets >= 0) & (buckets < len(peaks))
        if not valid.any():
            return
        # Shape at full height; loudness is already shown by the block's opacity.
        middle, half = block.center().y(), block.height() / 2 * 0.9
        values = peaks[buckets[valid]]
        xs = columns[valid]
        pen = QColor(color)
        pen.setAlphaF(0.9)
        painter.setPen(QPen(pen, 1))
        painter.drawLines([QLineF(x, middle - top * half, x, middle - bottom * half) for x, (bottom, top) in zip(xs, values)])

    def _paint_markers(self, painter: QPainter, schedule: dict, row_of: dict, lane_height: float, track: QRectF, active) -> None:
        pens = {
            "delay": QPen(QColor(active.text_muted), 1, Qt.PenStyle.DashLine),
            "loop": QPen(QColor(active.success), 1, Qt.PenStyle.DotLine),
            "child": QPen(QColor(active.accent), 1),
            "stop": QPen(QColor(active.error), 1, Qt.PenStyle.DashLine),
        }
        for marker in schedule["markers"]:
            pen = pens.get(marker["kind"])
            if pen is None:
                continue
            row = row_of.get(marker["node"], 0)
            top, bottom = track.top() + row * lane_height, track.top() + (row + 1) * lane_height
            painter.setPen(pen)
            for seconds in (marker["t"], marker.get("t2")):
                if seconds is not None:
                    x = self._x(seconds, track)
                    painter.drawLine(QLineF(x, top, x, bottom))
    # endregion

    # region interaction
    def mousePressEvent(self, event) -> None:
        track = self._track_rect()
        if event.button() == Qt.MouseButton.MiddleButton and not self._compact:
            self._pan_anchor = (event.position().x(), self._view_start, self._view_end)
        elif event.button() == Qt.MouseButton.LeftButton and event.position().x() >= track.left():
            self.seek_requested.emit(max(self._time(event.position().x(), track), 0.0))

    def mouseMoveEvent(self, event) -> None:
        track = self._track_rect()
        if self._pan_anchor is not None:
            x, start, end = self._pan_anchor
            shift = (x - event.position().x()) / track.width() * (end - start)
            shift = max(shift, -start)
            self._view_start, self._view_end = start + shift, end + shift
            self._user_zoomed = True
            self.update()
        elif event.buttons() & Qt.MouseButton.LeftButton and event.position().x() >= track.left():
            self.seek_requested.emit(max(self._time(event.position().x(), track), 0.0))

    def mouseReleaseEvent(self, event) -> None:
        self._pan_anchor = None

    def mouseDoubleClickEvent(self, event) -> None:
        if not self._compact:
            self._user_zoomed = False
            self._on_schedule(self._controller.schedule)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space:
            self._controller.toggle()
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event) -> None:
        if self._compact:
            return
        track = self._track_rect()
        anchor = self._time(event.position().x(), track)
        factor = 0.8 if event.angleDelta().y() > 0 else 1.25
        start = anchor - (anchor - self._view_start) * factor
        end = anchor + (self._view_end - anchor) * factor
        if end - start > 0.02:
            self._view_start, self._view_end = max(start, 0.0), end
            self._user_zoomed = True
            self.update()
    # endregion

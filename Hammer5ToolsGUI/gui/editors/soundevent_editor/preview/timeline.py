"""QPainter timeline of a scheduled sound event: one lane per event in the played tree."""

from __future__ import annotations

import math
import posixpath

import numpy
from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from gui.editors.soundevent_editor.preview.controller import PEAK_BUCKET, PreviewController
from gui.styles import theme

RULER_HEIGHT = 20
LABEL_WIDTH = 230
MINIMAP_HEIGHT = 26
FLAG_SIZE = 15
MARKER_LETTERS = {"delay": "D", "child": "C", "loop": "L", "end": "E", "stop": "X"}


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


def _range(info: dict, low: str, high: str, unit: str) -> str:
    a, b = info.get(low), info.get(high)
    if a is None and b is None:
        return ""
    a = a if a is not None else b
    b = b if b is not None else a
    return f"{a:g}{unit}" if a == b else f"{a:g}-{b:g}{unit}"


def lane_summary(schedule: dict, node: dict) -> str:
    """One line under a lane name: the fields that shape its timeline."""
    info = node.get("info", {})
    instances = [instance for instance in schedule["instances"] if instance["node"] == node["id"]]
    children = sum(1 for other in schedule["nodes"] if other["parent"] == node["id"])
    parts = []
    if not instances:
        parts.append(f"no vsnd, {children} children" if children else "no vsnd")
    if info.get("retrigger"):
        parts.append("retrig " + _range(info, "retrigger_interval_min", "retrigger_interval_max", " s"))
    if info.get("delay"):
        parts.append(f"delay {info['delay']:g} s")
    if any(marker["node"] == node["id"] and marker["kind"] == "loop" for marker in schedule["markers"]):
        parts.append("loop")
    if instances:
        if info.get("randomize_position_max_radius"):
            parts.append("ring " + _range(info, "randomize_position_min_radius", "randomize_position_max_radius", " u"))
        elif instances[0]["position"] is None:
            parts.append("2D")
        else:
            parts.append(f"{instances[0]['distance']:.0f} u -> {instances[0]['distanceGain']:.2f}")
    if info.get("pitch") not in (None, 1, 1.0):
        parts.append(f"pitch {info['pitch']:g}")
    return ", ".join(parts)


class TimelineView(QWidget):
    """Full view: ruler, lane headers with mute/solo, waveforms, markers, minimap. Compact: thin lanes, first cycle."""

    seek_requested = Signal(float)
    expand_requested = Signal()

    def __init__(self, controller: PreviewController, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._compact = compact
        self._view_start = 0.0
        self._view_end = 10.0
        self._user_zoomed = False
        self._follow = True
        self._drag: str | None = None
        self._pan_anchor: tuple[float, float, float] | None = None
        self.setMouseTracking(True)
        self.setMinimumHeight(36 if compact else 140)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        controller.schedule_changed.connect(self._on_schedule)
        controller.playhead_changed.connect(self._on_playhead)
        self.seek_requested.connect(controller.seek)

    # region view range
    def zoom(self, factor: float, anchor: float | None = None) -> None:
        anchor = (self._view_start + self._view_end) / 2 if anchor is None else anchor
        start = anchor - (anchor - self._view_start) * factor
        end = anchor + (self._view_end - anchor) * factor
        if end - start > 0.02:
            self._view_start, self._view_end = max(start, 0.0), end
            self._user_zoomed = True
            self.update()

    def fit(self) -> None:
        self._user_zoomed = False
        self._view_start, self._view_end = 0.0, self._fit_end(self._controller.schedule)
        self.update()

    def set_follow(self, follow: bool) -> None:
        self._follow = follow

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
                first_end[instance["node"]] = instance["end"] if instance["end"] is not None else instance["start"] + 5
        return max(max(first_end.values()) * 1.1, 2.0)

    def _on_playhead(self, seconds: float) -> None:
        span = self._view_end - self._view_start
        if not self._compact and self._follow and self._controller.playing and seconds > self._view_start + span * 0.9:
            self._view_start, self._view_end = seconds - span * 0.1, seconds + span * 0.9
        self.update()

    def _total(self) -> float:
        schedule = self._controller.schedule
        return max(self._controller.duration(), self._view_end, float(schedule["computedUntil"]) if schedule else 0.0, 1.0)

    def _track_rect(self) -> QRectF:
        if self._compact:
            return QRectF(0, 0, max(self.width(), 1), max(self.height(), 1))
        return QRectF(LABEL_WIDTH, RULER_HEIGHT, max(self.width() - LABEL_WIDTH, 1), max(self.height() - RULER_HEIGHT - MINIMAP_HEIGHT, 1))

    def _minimap_rect(self) -> QRectF:
        return QRectF(LABEL_WIDTH, self.height() - MINIMAP_HEIGHT + 2, max(self.width() - LABEL_WIDTH, 1), MINIMAP_HEIGHT - 4)

    def _lane_height(self, track: QRectF) -> float:
        count = max(len(self._controller.schedule["nodes"]), 1)
        height = track.height() / count
        return height if self._compact else min(max(height, 34), 72)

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
        if not schedule:
            painter.setPen(QColor(active.text_muted))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Select an event to preview" if not self._controller.event_name else "Simulating...")
            return
        track = self._track_rect()
        lane_height = self._lane_height(track)
        nodes = schedule["nodes"]
        row_of = {node["id"]: row for row, node in enumerate(nodes)}
        colors = _lane_colors()
        if not self._compact:
            self._paint_ruler(painter, track, schedule, active)
        for row, node in enumerate(nodes):
            lane = QRectF(track.left(), track.top() + row * lane_height, track.width(), lane_height)
            if row % 2:
                painter.fillRect(lane, QColor(active.surface))
            if not self._compact:
                self._paint_header(painter, schedule, node, QRectF(0, lane.top(), LABEL_WIDTH, lane_height), colors[row % len(colors)], active)
        painter.save()
        painter.setClipRect(track)
        for instance in schedule["instances"]:
            row = row_of.get(instance["node"], 0)
            lane = QRectF(track.left(), track.top() + row * lane_height, track.width(), lane_height)
            self._paint_instance(painter, instance, lane, track, colors[row % len(colors)], active)
        self._paint_markers(painter, schedule, row_of, lane_height, track, active)
        playhead = self._x(self._controller.position, track)
        painter.setPen(QPen(QColor(active.error), 1.5))
        painter.drawLine(QLineF(playhead, track.top(), playhead, track.bottom()))
        painter.restore()
        if not self._compact:
            painter.setPen(QColor(active.border))
            painter.drawLine(QLineF(LABEL_WIDTH - 0.5, 0, LABEL_WIDTH - 0.5, self.height()))
            self._paint_minimap(painter, schedule, row_of, colors, active)

    def _paint_ruler(self, painter: QPainter, track: QRectF, schedule: dict, active) -> None:
        painter.fillRect(QRectF(0, 0, self.width(), RULER_HEIGHT), QColor(active.surface_raised))
        painter.setPen(QColor(active.text_muted))
        computed = f"{self._view_start:.0f} - {self._view_end:.0f} s of {schedule['computedUntil']:.0f} s computed"
        painter.drawText(QRectF(6, 0, LABEL_WIDTH - 10, RULER_HEIGHT), Qt.AlignmentFlag.AlignVCenter, computed)
        step = _nice_step(self._view_end - self._view_start, track.width())
        tick = math.floor(self._view_start / step) * step
        while tick <= self._view_end:
            x = self._x(tick, track)
            if x >= track.left():
                painter.drawLine(QLineF(x, RULER_HEIGHT - 5, x, RULER_HEIGHT))
                painter.drawText(QPointF(x + 3, RULER_HEIGHT - 6), f"{tick:g}s")
            tick += step

    def _flag_rects(self, header: QRectF) -> tuple[QRectF, QRectF]:
        top = header.top() + 5
        return (QRectF(header.right() - 2 * FLAG_SIZE - 10, top, FLAG_SIZE, FLAG_SIZE),
                QRectF(header.right() - FLAG_SIZE - 6, top, FLAG_SIZE, FLAG_SIZE))

    def _paint_header(self, painter: QPainter, schedule: dict, node: dict, header: QRectF, color: QColor, active) -> None:
        depth, parent = 0, node["parent"]
        while parent >= 0 and depth < 8:
            depth += 1
            parent = schedule["nodes"][parent]["parent"]
        painter.fillRect(QRectF(header.left(), header.top() + 3, 3, header.height() - 6), color)
        text_left = 8 + depth * 12
        mute_rect, solo_rect = self._flag_rects(header)
        name_rect = QRectF(text_left, header.top() + 3, mute_rect.left() - text_left - 4, 16)
        painter.setPen(QColor(active.error if node["missing"] else active.text))
        name = node["event"] + (" ~" if node["approximate"] else "")
        painter.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter, painter.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, int(name_rect.width())))
        if header.height() >= 30:
            font = painter.font()
            small = QFont(font)
            small.setPointSizeF(max(font.pointSizeF() - 1.5, 6.5))
            painter.setFont(small)
            painter.setPen(QColor(active.text_muted))
            summary_rect = QRectF(text_left, header.top() + 19, header.width() - text_left - 6, 14)
            summary = "missing event" if node["missing"] else lane_summary(schedule, node)
            painter.drawText(summary_rect, Qt.AlignmentFlag.AlignVCenter, painter.fontMetrics().elidedText(summary, Qt.TextElideMode.ElideRight, int(summary_rect.width())))
            painter.setFont(font)
        for rect, letter, on, on_color in ((mute_rect, "M", node["id"] in self._controller.muted, active.warning),
                                           (solo_rect, "S", node["id"] in self._controller.soloed, active.success)):
            painter.setPen(QColor(active.border_strong))
            painter.setBrush(QColor(on_color) if on else Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)
            painter.setPen(QColor(active.background if on else active.text_muted))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, letter)
        painter.setBrush(Qt.BrushStyle.NoBrush)

    def _paint_instance(self, painter: QPainter, instance: dict, lane: QRectF, track: QRectF, color: QColor, active) -> None:
        end = instance["end"] if instance["end"] is not None else self._view_end + 1
        left, right = self._x(instance["start"], track), self._x(end, track)
        if right < track.left() or left > track.right():
            return
        inset = 1 if self._compact else 3
        block = QRectF(left, lane.top() + inset, max(right - left, 1.5), lane.height() - inset * 2)
        audible = self._controller.audible(instance["node"])
        fill = QColor(color)
        fill.setAlphaF((0.28 if audible else 0.08) * max(min(instance["volume"] * instance["distanceGain"], 1.0), 0.3))
        painter.fillRect(block, fill)
        if self._compact:
            painter.setPen(QPen(color, 1))
            painter.drawLine(QLineF(block.left(), block.top(), block.left(), block.bottom()))
            return
        if block.width() > 6:
            self._paint_wave(painter, instance, block, track, color if audible else QColor(active.text_disabled))
        painter.setPen(QPen(color, 1))
        painter.drawLine(QLineF(block.left(), block.top(), block.left(), block.bottom()))
        if block.width() > 60:
            painter.setPen(QColor(active.text))
            stem = posixpath.splitext(posixpath.basename(instance["file"]))[0]
            label = f"#{instance['index'] + 1} {stem}"
            text_rect = QRectF(block.left() + 4, block.top() + 1, block.width() - 8, 14)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft, painter.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, int(text_rect.width())))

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
        middle, half = block.center().y() + 6, (block.height() - 14) / 2
        values = peaks[buckets[valid]]
        pen = QColor(color)
        pen.setAlphaF(0.85)
        painter.setPen(QPen(pen, 1))
        painter.drawLines([QLineF(x, middle - top * half, x, middle - bottom * half) for x, (bottom, top) in zip(columns[valid], values)])

    def _paint_markers(self, painter: QPainter, schedule: dict, row_of: dict, lane_height: float, track: QRectF, active) -> None:
        colors = {"delay": active.text_muted, "child": active.accent, "loop": active.success, "end": active.text_muted, "stop": active.error}
        for marker in schedule["markers"]:
            kind = marker["kind"]
            if kind not in MARKER_LETTERS or (self._compact and kind != "delay"):
                continue
            row = row_of.get(marker["node"], 0)
            top, bottom = track.top() + row * lane_height, track.top() + (row + 1) * lane_height
            color = QColor(colors[kind])
            for seconds in (marker["t"], marker.get("t2")):
                if seconds is None:
                    continue
                x = self._x(seconds, track)
                painter.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
                painter.drawLine(QLineF(x, top, x, bottom))
                if not self._compact and kind != "end":
                    badge = QRectF(x - 6, bottom - 14, 12, 12)
                    painter.fillRect(badge, color)
                    painter.setPen(QColor(active.background))
                    painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, MARKER_LETTERS[kind])

    def _paint_minimap(self, painter: QPainter, schedule: dict, row_of: dict, colors: list[QColor], active) -> None:
        rect = self._minimap_rect()
        painter.fillRect(QRectF(0, rect.top() - 2, self.width(), MINIMAP_HEIGHT), QColor(active.surface_raised))
        painter.setPen(QColor(active.text_muted))
        painter.drawText(QRectF(6, rect.top(), LABEL_WIDTH - 10, rect.height()), Qt.AlignmentFlag.AlignVCenter, "overview  (drag = scroll)")
        total = self._total()
        rows = max(len(schedule["nodes"]), 1)
        row_height = rect.height() / rows
        for instance in schedule["instances"]:
            row = row_of.get(instance["node"], 0)
            end = instance["end"] if instance["end"] is not None else total
            x0 = rect.left() + instance["start"] / total * rect.width()
            x1 = rect.left() + end / total * rect.width()
            painter.fillRect(QRectF(x0, rect.top() + row * row_height, max(x1 - x0, 1), max(row_height - 1, 1)), colors[row % len(colors)])
        box = QRectF(rect.left() + self._view_start / total * rect.width(), rect.top(),
                     (self._view_end - self._view_start) / total * rect.width(), rect.height())
        painter.setPen(QPen(QColor(active.text), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(box)
        x = rect.left() + self._controller.position / total * rect.width()
        painter.setPen(QPen(QColor(active.error), 1))
        painter.drawLine(QLineF(x, rect.top(), x, rect.bottom()))
    # endregion

    # region interaction
    def _instance_at(self, position: QPointF) -> dict | None:
        schedule = self._controller.schedule
        if not schedule:
            return None
        track = self._track_rect()
        if not track.contains(position):
            return None
        row = int((position.y() - track.top()) // self._lane_height(track))
        if row >= len(schedule["nodes"]):
            return None
        node, seconds = schedule["nodes"][row]["id"], self._time(position.x(), track)
        for instance in reversed(schedule["instances"]):
            end = instance["end"] if instance["end"] is not None else math.inf
            if instance["node"] == node and instance["start"] <= seconds < end:
                return instance
        return None

    def _header_flag_at(self, position: QPointF) -> tuple[int, bool] | None:
        schedule = self._controller.schedule
        if self._compact or not schedule or position.x() >= LABEL_WIDTH:
            return None
        track = self._track_rect()
        lane_height = self._lane_height(track)
        row = int((position.y() - track.top()) // lane_height)
        if position.y() < track.top() or row >= len(schedule["nodes"]):
            return None
        header = QRectF(0, track.top() + row * lane_height, LABEL_WIDTH, lane_height)
        mute_rect, solo_rect = self._flag_rects(header)
        node = schedule["nodes"][row]["id"]
        if mute_rect.contains(position):
            return node, False
        if solo_rect.contains(position):
            return node, True
        return None

    def _scroll_minimap(self, x: float) -> None:
        rect = self._minimap_rect()
        span = self._view_end - self._view_start
        center = (x - rect.left()) / rect.width() * self._total()
        self._view_start = max(center - span / 2, 0.0)
        self._view_end = self._view_start + span
        self._user_zoomed = True
        self.update()

    def mousePressEvent(self, event) -> None:
        position = event.position()
        track = self._track_rect()
        flag = self._header_flag_at(position)
        if flag is not None and event.button() == Qt.MouseButton.LeftButton:
            self._controller.toggle_lane(*flag)
        elif event.button() == Qt.MouseButton.MiddleButton and not self._compact:
            self._pan_anchor = (position.x(), self._view_start, self._view_end)
        elif event.button() == Qt.MouseButton.LeftButton and not self._compact and position.y() >= self._minimap_rect().top() - 2 and position.x() >= LABEL_WIDTH:
            self._drag = "minimap"
            self._scroll_minimap(position.x())
        elif event.button() == Qt.MouseButton.LeftButton and position.x() >= track.left():
            self._drag = "seek"
            self.seek_requested.emit(max(self._time(position.x(), track), 0.0))

    def mouseMoveEvent(self, event) -> None:
        position = event.position()
        track = self._track_rect()
        if self._pan_anchor is not None:
            x, start, end = self._pan_anchor
            shift = max((x - position.x()) / track.width() * (end - start), -start)
            self._view_start, self._view_end = start + shift, end + shift
            self._user_zoomed = True
            self.update()
        elif self._drag == "minimap":
            self._scroll_minimap(position.x())
        elif self._drag == "seek":
            self.seek_requested.emit(max(self._time(position.x(), track), 0.0))
        else:
            instance = self._instance_at(position)
            if instance is None:
                QToolTip.hideText()
                return
            end = "loops" if instance["end"] is None else f"{instance['end']:.2f} s"
            where = "2D" if instance["position"] is None else "pos {:.0f}, {:.0f}, {:.0f}".format(*instance["position"])
            QToolTip.showText(event.globalPosition().toPoint(), (
                f"#{instance['index'] + 1}  {instance['file']}\n"
                f"start {instance['start']:.2f} s, end {end}, offset {instance['fileOffset']:.2f} s\n"
                f"volume {instance['volume']:.2f}, pitch {instance['pitch']:.2f}, track {instance['track'] + 1}\n"
                f"{where}, distance {instance['distance']:.0f} u -> gain {instance['distanceGain']:.2f}"
            ), self)

    def mouseReleaseEvent(self, event) -> None:
        self._pan_anchor = None
        self._drag = None

    def mouseDoubleClickEvent(self, event) -> None:
        if self._compact:
            self.expand_requested.emit()
        elif self._header_flag_at(event.position()) is None:
            self.fit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space:
            self._controller.toggle()
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event) -> None:
        if not self._compact:
            self.zoom(0.8 if event.angleDelta().y() > 0 else 1.25, self._time(event.position().x(), self._track_rect()))
    # endregion

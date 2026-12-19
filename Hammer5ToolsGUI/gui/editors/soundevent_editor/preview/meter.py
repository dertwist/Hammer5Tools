"""Vertical stereo level meter of the preview's master output, beside the Preview Timeline lanes."""

from __future__ import annotations

import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import QWidget

from gui.editors.soundevent_editor.audio_player import apply_meter_gradient
from gui.editors.soundevent_editor.levels import FLOOR_DB, RELEASE_DB_PER_S, MeterChannel, meter_fraction
from gui.editors.soundevent_editor.preview.controller import PreviewController
from gui.styles import theme

GR_RANGE_DB = 20.0  # gain reduction bar full scale
TICKS_DB = (-6, -12, -20, -40)


class OutputMeter(QWidget):
    """L/R bars from -60 to 0 dBFS with peak hold, a latched over light (click to clear) and compressor reduction."""

    WIDTH = 30

    def __init__(self, controller: PreviewController, top: int, bottom: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._top, self._bottom = top, bottom  # aligns the bars with the timeline lanes
        self.channels = (MeterChannel(), MeterChannel())
        self.reduction_db = 0.0
        self._last_position = 0.0
        self._last_tick = time.monotonic()
        self.setFixedWidth(self.WIDTH)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Output true peak after the master compressor (dBFS), with its gain reduction in the thin bar.\n"
                        "The top label turns into OVER above 0 dBFS and stays lit until clicked.")
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)
        controller.playing_changed.connect(self._on_playing)

    def _on_playing(self, playing: bool) -> None:
        self._last_position = self._controller.position
        self._last_tick = time.monotonic()
        if playing:
            self._timer.start()

    def _tick(self) -> None:
        now = time.monotonic()
        dt, self._last_tick = now - self._last_tick, now
        if self._controller.playing:
            position = self._controller.position
            left, right, reduction = self._controller.output_levels(self._last_position, max(position, self._last_position + 1e-3))
            self._last_position = position
        else:
            left = right = reduction = 0.0
        self.feed(left, right, reduction, dt)
        if not self._controller.playing and not any(channel.active for channel in self.channels) and self.reduction_db > -0.1:
            self._timer.stop()

    def feed(self, left: float, right: float, reduction_db: float, dt: float) -> None:
        for channel, peak in zip(self.channels, (left, right)):
            channel.update(peak, dt)
        # Reduction shows instantly and recovers at the release rate, like the bars.
        self.reduction_db = min(reduction_db, min(self.reduction_db + RELEASE_DB_PER_S * dt, 0.0))
        self.update()

    def mousePressEvent(self, event) -> None:
        for channel in self.channels:
            channel.reset_clip()
        self.update()

    def paintEvent(self, event) -> None:
        active = theme.get_theme()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(active.surface_raised))
        bars = QRectF(3, self._top, 8, max(self.height() - self._top - self._bottom, 1))
        gradient = QLinearGradient(0, bars.bottom(), 0, bars.top())
        apply_meter_gradient(gradient)
        for index, channel in enumerate(self.channels):
            bar = bars.translated(index * 10, 0)
            painter.fillRect(bar, QColor(active.surface))
            fill = meter_fraction(channel.level_db) * bar.height()
            painter.fillRect(QRectF(bar.left(), bar.bottom() - fill, bar.width(), fill), QBrush(gradient))
            if channel.hold_db > FLOOR_DB:
                y = bar.bottom() - meter_fraction(channel.hold_db) * bar.height()
                painter.fillRect(QRectF(bar.left(), max(y - 1, bar.top()), bar.width(), 2),
                                 QColor(active.error if channel.hold_db > 0 else active.warning))
        # Gain reduction hangs down from the top, 0..-20 dB over the full height.
        reduction = QRectF(23, bars.top(), 4, bars.height())
        painter.fillRect(reduction, QColor(active.surface))
        depth = min(-self.reduction_db / GR_RANGE_DB, 1.0) * reduction.height()
        painter.fillRect(QRectF(reduction.left(), reduction.top(), reduction.width(), depth), QColor(active.accent))
        painter.setPen(QColor(active.border))
        for db in TICKS_DB:
            y = bars.bottom() - meter_fraction(db) * bars.height()
            painter.drawLine(0, round(y), 2, round(y))
        # The ruler row names the tap point and turns into the latched over light.
        clipped = any(channel.clipped for channel in self.channels)
        font = painter.font()
        font.setPointSize(6)
        font.setBold(True)
        painter.setFont(font)
        light = QRectF(1, 1, self.width() - 2, max(self._top - 2, 8))
        painter.fillRect(light, QColor(active.error if clipped else active.surface))
        painter.setPen(QColor(active.text if clipped else active.text_muted))
        painter.drawText(light, Qt.AlignmentFlag.AlignCenter, "OVER" if clipped else "POST")
        font.setPointSize(7)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(active.error if clipped else active.text_muted))
        peak = max(channel.max_db for channel in self.channels)
        text = "-inf" if peak <= -120 else f"{peak:.0f}"
        painter.drawText(QRectF(0, self.height() - self._bottom, self.width(), self._bottom), Qt.AlignmentFlag.AlignCenter, text)

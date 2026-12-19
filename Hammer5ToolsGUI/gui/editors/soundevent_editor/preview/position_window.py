"""Play-position window: drag the listener in a top (X/Y) and side (X/Z) view of the event's sources."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.editors.soundevent_editor.preview.controller import PreviewController
from gui.styles import theme

ICON_PATH = ":/icons/icons/player_character.png"
ICON_SIZE = 30


class _PlaneView(QWidget):
    """Orthographic view on two world axes; the listener icon is draggable."""

    moved = Signal(object)

    def __init__(self, controller: PreviewController, axes: tuple[int, int], title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._axes = axes
        self._title = title
        self._dragging = False
        self._icon = QPixmap(ICON_PATH).scaled(ICON_SIZE, ICON_SIZE, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.setMinimumSize(220, 160)
        controller.schedule_changed.connect(self.update)
        controller.listener_changed.connect(self.update)

    def _sources(self) -> list[tuple[float, float, float]]:
        schedule = self._controller.schedule or {}
        seen = []
        for instance in schedule.get("instances", []):
            position = instance.get("position")
            if position is not None and tuple(position) not in seen:
                seen.append(tuple(position))
        return seen

    def _extent(self, sources) -> float:
        values = [abs(value) for point in [*sources, self._controller.listener] for value in (point[self._axes[0]], point[self._axes[1]])]
        return max(max(values, default=0) * 1.25, 512.0)

    def _mapper(self):
        extent = self._extent(self._sources())
        side = min(self.width(), self.height()) - 16
        scale = side / (2 * extent)
        center = QPointF(self.width() / 2, self.height() / 2)

        def to_screen(point) -> QPointF:
            return QPointF(center.x() + point[self._axes[0]] * scale, center.y() - point[self._axes[1]] * scale)

        def to_world(position: QPointF) -> tuple[float, float]:
            return (position.x() - center.x()) / scale, (center.y() - position.y()) / scale

        return to_screen, to_world, extent

    def paintEvent(self, event) -> None:
        active = theme.get_theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(active.surface_input))
        to_screen, _, extent = self._mapper()
        origin = to_screen((0, 0, 0))
        painter.setPen(QPen(QColor(active.border), 1))
        step = 10 ** math.floor(math.log10(extent))
        tick = -math.floor(extent / step) * step
        while tick <= extent:
            a = to_screen(tuple(tick if index == self._axes[0] else 0 for index in range(3)))
            b = to_screen(tuple(tick if index == self._axes[1] else 0 for index in range(3)))
            painter.drawLine(QPointF(a.x(), 0), QPointF(a.x(), self.height()))
            painter.drawLine(QPointF(0, b.y()), QPointF(self.width(), b.y()))
            tick += step
        painter.setPen(QPen(QColor(active.border_strong), 1))
        painter.drawLine(QPointF(origin.x(), 0), QPointF(origin.x(), self.height()))
        painter.drawLine(QPointF(0, origin.y()), QPointF(self.width(), origin.y()))

        listener = to_screen(self._controller.listener)
        painter.setPen(QPen(QColor(active.text_muted), 1, Qt.PenStyle.DashLine))
        for source in self._sources():
            painter.drawLine(listener, to_screen(source))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(active.warning))
        for source in self._sources():
            painter.drawEllipse(to_screen(source), 5, 5)
        painter.drawPixmap(QRectF(listener.x() - ICON_SIZE / 2, listener.y() - ICON_SIZE / 2, ICON_SIZE, ICON_SIZE), self._icon, QRectF(self._icon.rect()))
        painter.setPen(QColor(active.text_muted))
        names = "XYZ"
        painter.drawText(QRectF(6, 4, self.width() - 12, 16), Qt.AlignmentFlag.AlignLeft, f"{self._title} ({names[self._axes[0]]}/{names[self._axes[1]]})")
        painter.drawText(QRectF(6, 4, self.width() - 12, 16), Qt.AlignmentFlag.AlignRight, f"\u00b1{extent:.0f} u")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._move_to(event.position())

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._move_to(event.position())

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False

    def _move_to(self, position: QPointF) -> None:
        _, to_world, _ = self._mapper()
        first, second = to_world(position)
        listener = list(self._controller.listener)
        listener[self._axes[0]], listener[self._axes[1]] = round(first), round(second)
        self.moved.emit(tuple(listener))


class PlayPositionWindow(QDialog):
    """Session-only listener position used for distance gain, panning and relative positions."""

    def __init__(self, controller: PreviewController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Play Position")
        self._controller = controller
        layout = QVBoxLayout(self)
        views = QHBoxLayout()
        for axes, title in (((0, 1), "Top"), ((0, 2), "Side")):
            view = _PlaneView(controller, axes, title, self)
            view.moved.connect(controller.set_listener)
            views.addWidget(view, 1)
        layout.addLayout(views, 1)

        row = QHBoxLayout()
        self._spins = []
        for index, name in enumerate("XYZ"):
            row.addWidget(QLabel(name, self))
            spin = QDoubleSpinBox(self)
            spin.setRange(-65536, 65536)
            spin.setDecimals(0)
            spin.setSingleStep(16)
            spin.setValue(controller.listener[index])
            spin.valueChanged.connect(self._on_spin)
            self._spins.append(spin)
            row.addWidget(spin, 1)
        reset = QPushButton("Origin", self)
        reset.setProperty("h5Component", "legacyButton")
        reset.clicked.connect(lambda: controller.set_listener((0.0, 0.0, 0.0)))
        row.addWidget(reset)
        layout.addLayout(row)
        hint = QLabel("Sources come from the simulated instances. Events without a position play as 2D.", self)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        controller.listener_changed.connect(self._sync_spins)
        self.resize(560, 340)

    def _on_spin(self) -> None:
        position = tuple(spin.value() for spin in self._spins)
        if position != self._controller.listener:
            self._controller.set_listener(position)

    def _sync_spins(self, position) -> None:
        for spin, value in zip(self._spins, position):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)

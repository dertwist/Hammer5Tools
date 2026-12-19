"""Play-position window: drag the listener over a top (X/Y) and side (Z) view of the event's sources."""

from __future__ import annotations

import math
import re

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from gui.editors.soundevent_editor.preview.controller import PreviewController
from gui.editors.soundevent_editor.preview.transport import ROW_HEIGHT, _separator
from gui.styles import theme

LISTENER_ICON = ":/icons/icons/player_character.png"
SOURCE_ICON = ":/icons/volume_up.png"
AXIS_X = QColor("#e0443e")
AXIS_Y = QColor("#3ecf5a")
SNAP = 16.0


def short_name(event: str) -> str:
    return event.rsplit(".", 1)[-1] if "." in event else event


def curve_radii(node: dict) -> tuple[float, float]:
    """(full, silent) distances of a node's distance curve; the engine default falls off to 0 at 1000 u."""
    points = node.get("curves", {}).get("distance_volume_mapping_curve")
    if not points:
        return 0.0, 1000.0
    full = max((x for x, y in points if y >= 0.99), default=points[0][0])
    silent = min((x for x, y in points if y <= 0.001 and x > full), default=points[-1][0])
    return full, silent


def source_rows(schedule: dict | None) -> list[tuple[dict, dict | None]]:
    """Each node of the played tree with its first instance (None when it has none)."""
    if not schedule:
        return []
    first = {}
    for instance in schedule["instances"]:
        first.setdefault(instance["node"], instance)
    return [(node, first.get(node["id"])) for node in schedule["nodes"]]


def describe_source(node: dict, instance: dict | None) -> str:
    info = node.get("info", {})
    name = short_name(node["event"])
    if instance is None:
        return ""
    if info.get("randomize_position_max_radius"):
        return f"{name}\tring {info.get('randomize_position_min_radius', 0):g}-{info['randomize_position_max_radius']:g}"
    if instance["position"] is None:
        return f"{name}\t2D"
    return f"{name}\t{instance['distance']:.0f} u \u00b7 {instance['distanceGain']:.2f}"


class _View(QWidget):
    """Shared painting for the two views; subclasses map world <-> screen."""

    moved = Signal(object)

    def __init__(self, window: PlayPositionWindow) -> None:
        super().__init__(window)
        self._window = window
        self._controller = window.controller
        self._listener_icon = QPixmap(LISTENER_ICON)
        self._source_icon = QPixmap(SOURCE_ICON)
        self._dragging = False
        self._controller.schedule_changed.connect(self.update)
        self._controller.listener_changed.connect(self.update)

    def _sources(self):
        seen = []
        for instance in (self._controller.schedule or {}).get("instances", []):
            if instance["position"] is not None and tuple(instance["position"]) not in seen:
                seen.append(tuple(instance["position"]))
        return seen

    def _icon(self, painter: QPainter, pixmap: QPixmap, center: QPointF, size: float) -> None:
        if pixmap.isNull():
            # Stale compiled resources: still mark the spot (orange = listener, grey = source).
            color = QColor("#f07c22") if pixmap is self._listener_icon else QColor("#bbbbbb")
            painter.setPen(QPen(QColor("#202020"), 1.5))
            painter.setBrush(color)
            painter.drawEllipse(center, size / 4, size / 4)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            return
        painter.drawPixmap(QRectF(center.x() - size / 2, center.y() - size / 2, size, size), pixmap, QRectF(pixmap.rect()))

    def _snap(self, value: float, event) -> float:
        if self._window.snap_box.isChecked() or event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            return round(value / SNAP) * SNAP
        return round(value)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_to(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._drag_to(event)

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False

    def _drag_to(self, event) -> None:
        raise NotImplementedError


class TopView(_View):
    """X right, Y up. Wheel zooms, middle-drag pans, left-drag moves the listener."""

    def __init__(self, window: PlayPositionWindow) -> None:
        super().__init__(window)
        self._scale: float | None = None
        self._center = QPointF(0, 0)
        self._pan: tuple[QPointF, QPointF] | None = None
        self.setMinimumSize(320, 260)
        self.setToolTip("Top view. Drag: move listener, wheel: zoom, middle-drag: pan, Shift: snap")

    def fit(self) -> None:
        points = [*self._sources(), self._controller.listener]
        extent = max((max(abs(p[0]), abs(p[1])) for p in points), default=0)
        for node, _instance in source_rows(self._controller.schedule):
            ring = node.get("info", {}).get("randomize_position_max_radius", 0)
            extent = max(extent, ring + max(abs(value) for value in self._controller.listener[:2]))
        self._scale = (min(self.width(), self.height()) - 40) / (2 * max(extent * 1.15, 512.0))
        self._center = QPointF(0, 0)
        self.update()

    def to_screen(self, x: float, y: float) -> QPointF:
        if self._scale is None:
            self.fit()
        return QPointF(self.width() / 2 + (x - self._center.x()) * self._scale, self.height() / 2 - (y - self._center.y()) * self._scale)

    def to_world(self, point: QPointF) -> tuple[float, float]:
        return (point.x() - self.width() / 2) / self._scale + self._center.x(), (self.height() / 2 - point.y()) / self._scale + self._center.y()

    def paintEvent(self, event) -> None:
        active = theme.get_theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(active.surface_input))
        self.to_screen(0, 0)
        self._paint_grid(painter, active)
        listener = self._controller.listener
        here = self.to_screen(listener[0], listener[1])
        show_curves = self._window.curve_box.isChecked()
        show_rings = self._window.ring_box.isChecked()
        small = painter.font()
        small.setPointSizeF(max(small.pointSizeF() - 1, 7))
        painter.setFont(small)
        for node, instance in source_rows(self._controller.schedule):
            info = node.get("info", {})
            ring = info.get("randomize_position_max_radius")
            if show_rings and ring and instance is not None:
                base = listener if info.get("relative") else info.get("position", (0, 0, 0))
                center = self.to_screen(base[0], base[1])
                painter.setPen(QPen(QColor(active.accent), 1, Qt.PenStyle.DashLine))
                for radius in (info.get("randomize_position_min_radius", 0), ring):
                    if radius > 0:
                        painter.drawEllipse(center, radius * self._scale, radius * self._scale)
                painter.drawText(QRectF(center.x() - 100, center.y() - ring * self._scale - 16, 200, 14), Qt.AlignmentFlag.AlignCenter, short_name(node["event"]))
            if instance is None or instance["position"] is None or ring:
                continue
            source = self.to_screen(instance["position"][0], instance["position"][1])
            if show_curves:
                full, silent = curve_radii(node)
                painter.setPen(QPen(QColor(active.warning), 1, Qt.PenStyle.DotLine))
                for radius in (full, silent):
                    if radius > 0:
                        painter.drawEllipse(source, radius * self._scale, radius * self._scale)
            painter.setPen(QPen(QColor(active.text_muted), 1, Qt.PenStyle.DashLine))
            painter.drawLine(here, source)
            painter.setPen(QColor(active.text))
            painter.drawText(source + QPointF(12, 4), short_name(node["event"]))
        for position in self._sources():
            self._icon(painter, self._source_icon, self.to_screen(position[0], position[1]), 20)
        self._icon(painter, self._listener_icon, here, 30)

    def _paint_grid(self, painter: QPainter, active) -> None:
        grid = float(self._window.grid_spin.value())
        while grid * self._scale < 16:
            grid *= 4
        left, top = self.to_world(QPointF(0, 0))
        right, bottom = self.to_world(QPointF(self.width(), self.height()))
        painter.setPen(QPen(QColor(active.border), 1))
        x = math.floor(left / grid) * grid
        while x <= right:
            screen = self.to_screen(x, 0).x()
            painter.drawLine(QPointF(screen, 0), QPointF(screen, self.height()))
            x += grid
        y = math.floor(bottom / grid) * grid
        while y <= top:
            screen = self.to_screen(0, y).y()
            painter.drawLine(QPointF(0, screen), QPointF(self.width(), screen))
            y += grid
        origin = self.to_screen(0, 0)
        painter.setPen(QPen(AXIS_X, 2))
        painter.drawLine(QPointF(0, origin.y()), QPointF(self.width(), origin.y()))
        painter.setPen(QPen(AXIS_Y, 2))
        painter.drawLine(QPointF(origin.x(), 0), QPointF(origin.x(), self.height()))

    def wheelEvent(self, event) -> None:
        anchor = self.to_world(event.position())
        self._scale *= 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        after = self.to_world(event.position())
        self._center += QPointF(anchor[0] - after[0], anchor[1] - after[1])
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan = (event.position(), QPointF(self._center))
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._pan is not None:
            start, center = self._pan
            delta = event.position() - start
            self._center = center + QPointF(-delta.x() / self._scale, delta.y() / self._scale)
            self.update()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pan = None
        super().mouseReleaseEvent(event)

    def _drag_to(self, event) -> None:
        x, y = self.to_world(event.position())
        self.moved.emit((self._snap(x, event), self._snap(y, event), self._controller.listener[2]))


class SideView(_View):
    """Z only: drag vertically to change the listener height."""

    def __init__(self, window: PlayPositionWindow) -> None:
        super().__init__(window)
        self.setFixedWidth(70)
        self.setToolTip("Height (Z). Drag vertically.")

    def _scale(self) -> float:
        values = [abs(position[2]) for position in self._sources()] + [abs(self._controller.listener[2])]
        return (self.height() / 2 - 30) / max(max(values) * 1.3, 256.0)

    def _y(self, z: float) -> float:
        return self.height() / 2 - z * self._scale()

    def paintEvent(self, event) -> None:
        active = theme.get_theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(active.surface_input))
        painter.setPen(QPen(QColor(active.border), 1))
        grid = float(self._window.grid_spin.value())
        while grid * self._scale() < 16:
            grid *= 4
        z = -math.floor(self.height() / 2 / self._scale() / grid) * grid
        while self._y(z) > 0:
            painter.drawLine(QPointF(0, self._y(z)), QPointF(self.width(), self._y(z)))
            z += grid
        painter.setPen(QPen(AXIS_X, 2))
        painter.drawLine(QPointF(0, self._y(0)), QPointF(self.width(), self._y(0)))
        listener_z = self._controller.listener[2]
        for position in self._sources():
            self._icon(painter, self._source_icon, QPointF(self.width() * 0.72, self._y(position[2])), 16)
        self._icon(painter, self._listener_icon, QPointF(self.width() * 0.35, self._y(listener_z)), 30)

    def _drag_to(self, event) -> None:
        z = (self.height() / 2 - event.position().y()) / self._scale()
        x, y, _ = self._controller.listener
        self.moved.emit((x, y, self._snap(z, event)))


class PlayPositionWindow(QDialog):
    """Session-only listener position used for distance gain, panning and player-relative positions."""

    def __init__(self, controller: PreviewController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.resize(760, 430)
        body = QHBoxLayout(self)
        body.setContentsMargins(6, 6, 6, 6)
        body.setSpacing(4)

        self.curve_box = self._toggle(":/icons/radio_button_unchecked_24dp.svg", "Show distance falloff rings (full / silent)", True)
        self.ring_box = self._toggle(":/valve_common/icons/tools/hammer/randomize_choices.png", "Show random-position rings", True)
        self.snap_box = self._toggle(":/valve_common/icons/tools/hammer/toggle_snap_grid.png", "Snap the listener to 16 u (or hold Shift)", False)
        self.grid_spin = QSpinBox(self)
        self.grid_spin.setRange(16, 4096)
        self.grid_spin.setSingleStep(16)
        self.grid_spin.setValue(128)
        self.grid_spin.setToolTip("Grid size (u)")
        self.grid_spin.setPrefix("grid ")
        self.grid_spin.setFixedHeight(ROW_HEIGHT)
        self.grid_spin.valueChanged.connect(self._repaint)

        self.top_view = TopView(self)
        self.side_view = SideView(self)
        body.addWidget(self.top_view, 1)
        body.addWidget(self.side_view)
        for view in (self.top_view, self.side_view):
            view.moved.connect(controller.set_listener)

        panel = QVBoxLayout()
        panel.setSpacing(3)
        form = QFormLayout()
        form.setVerticalSpacing(2)
        self._spins = []
        for index, axis in enumerate("XYZ"):
            spin = QDoubleSpinBox(self)
            spin.setRange(-65536, 65536)
            spin.setDecimals(0)
            spin.setSingleStep(16)
            spin.setFixedHeight(ROW_HEIGHT)
            spin.setValue(controller.listener[index])
            spin.valueChanged.connect(self._on_spin)
            self._spins.append(spin)
            form.addRow(axis, spin)
        panel.addLayout(form)

        actions = QHBoxLayout()
        actions.setSpacing(2)
        for icon, tip, slot in (
            (":/valve_common/icons/tools/common/paste.png", "Paste getpos output from the clipboard (setpos x y z)", self._paste),
            (":/valve_common/icons/tools/common/home.png", "Move to the origin (0 0 0)", lambda: controller.set_listener((0.0, 0.0, 0.0))),
            (SOURCE_ICON, "Stand on the first positioned source", self._at_source),
        ):
            button = self._button(icon, tip)
            button.clicked.connect(slot)
            actions.addWidget(button)
        actions.addWidget(_separator(self))
        for widget in (self.curve_box, self.ring_box, self.snap_box):
            actions.addWidget(widget)
        actions.addStretch(1)
        panel.addLayout(actions)

        self.sources_label = QLabel(self)
        self.sources_label.setProperty("h5Component", "soundeventPreviewNote")
        self.sources_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        panel.addWidget(self.sources_label)
        panel.addStretch(1)

        panel.addWidget(self.grid_spin)
        side = QWidget(self)
        side.setFixedWidth(200)
        side.setLayout(panel)
        body.addWidget(side)

        controller.listener_changed.connect(self._sync_spins)
        controller.schedule_changed.connect(self._update_sources)
        self._update_sources(controller.schedule)

    def _button(self, icon: str, tip: str) -> QToolButton:
        button = QToolButton(self)
        button.setIcon(QIcon(icon))
        button.setIconSize(QSize(14, 14))
        button.setFixedSize(ROW_HEIGHT, ROW_HEIGHT)
        button.setToolTip(tip)
        button.setAutoRaise(True)
        return button

    def _toggle(self, icon: str, tip: str, checked: bool) -> QToolButton:
        button = self._button(icon, tip)
        button.setCheckable(True)
        button.setChecked(checked)
        button.toggled.connect(self._repaint)
        return button

    def _repaint(self) -> None:
        self.top_view.update()
        self.side_view.update()

    def _update_sources(self, schedule) -> None:
        self.setWindowTitle(f"Play position - {self.controller.event_name or 'no event'}")
        rows = [row for row in (describe_source(node, instance) for node, instance in source_rows(schedule)) if row]
        self.sources_label.setText("<table>" + "".join(
            "<tr><td>{}</td><td style='padding-left:8px'>{}</td></tr>".format(*row.split("\t")) for row in rows) + "</table>")

    def _on_spin(self) -> None:
        position = tuple(spin.value() for spin in self._spins)
        if position != self.controller.listener:
            self.controller.set_listener(position)

    def _sync_spins(self, position) -> None:
        for spin, value in zip(self._spins, position):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)

    def _paste(self) -> None:
        text = QGuiApplication.clipboard().text()
        match = re.search(r"setpos\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)", text) or re.search(r"(-?[\d.]+)[\s,]+(-?[\d.]+)[\s,]+(-?[\d.]+)", text)
        if match:
            self.controller.set_listener(tuple(float(value) for value in match.groups()))

    def _at_source(self) -> None:
        for _node, instance in source_rows(self.controller.schedule):
            if instance is not None and instance["position"] is not None:
                self.controller.set_listener(tuple(instance["position"]))
                return

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.top_view.fit()

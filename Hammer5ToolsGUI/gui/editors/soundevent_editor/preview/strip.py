"""Compact strip under the property editor and the full Preview Timeline panel for the dock."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from gui.editors.soundevent_editor.preview.controller import PreviewController
from gui.editors.soundevent_editor.preview.timeline import TimelineView
from gui.editors.soundevent_editor.preview.transport import TransportBar


class InGameSection(QWidget):
    """Collapsed "In-game (CS2)" console transport; moves between the strip and the dock."""

    def __init__(self, player: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        toggle = QToolButton(self)
        toggle.setText("In-game (CS2 console)")
        toggle.setCheckable(True)
        toggle.setAutoRaise(True)
        toggle.setArrowType(Qt.ArrowType.RightArrow)
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setToolTip("Play the saved and compiled event in a CS2 launched by Hammer5Tools. No seed or position control.")
        player.setVisible(False)

        def on_toggle(checked: bool) -> None:
            toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
            player.setVisible(checked)

        toggle.toggled.connect(on_toggle)
        layout.addWidget(toggle)
        layout.addWidget(player)


class PreviewStrip(QWidget):
    """Compact mode: transport and a first-cycle mini timeline. Hidden while the dock is open."""

    def __init__(self, controller: PreviewController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(2)
        self.transport = TransportBar(controller, full=False, parent=self)
        layout.addWidget(self.transport)
        self.timeline = TimelineView(controller, compact=True, parent=self)
        self.timeline.setFixedHeight(44)
        self.timeline.expand_requested.connect(self.transport.toggle_view_requested)
        layout.addWidget(self.timeline)
        self.section_layout = layout


class PreviewPanel(QWidget):
    """Full mode for the Preview Timeline dock: every control plus the zoomable timeline."""

    def __init__(self, controller: PreviewController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 0, 2, 2)
        layout.setSpacing(2)
        self.transport = TransportBar(controller, full=True, parent=self)
        layout.addWidget(self.transport)
        self.timeline = TimelineView(controller, compact=False, parent=self)
        self.transport.zoom_requested.connect(self.timeline.zoom)
        self.transport.fit_requested.connect(self.timeline.fit)
        self.transport.follow_toggled.connect(self.timeline.set_follow)
        layout.addWidget(self.timeline, 1)
        self.status_label = QLabel(self)
        self.status_label.setProperty("h5Component", "soundeventPreviewStatus")
        layout.addWidget(self.status_label)
        controller.schedule_changed.connect(lambda _schedule: self.status_label.setText(controller.stats()))
        self.section_layout = layout

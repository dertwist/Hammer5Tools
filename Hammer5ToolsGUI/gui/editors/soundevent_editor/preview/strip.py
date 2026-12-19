"""Compact strip under the property editor and the full Preview Timeline panel for the dock."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from gui.editors.soundevent_editor.preview.controller import PreviewController
from gui.editors.soundevent_editor.preview.meter import OutputMeter
from gui.editors.soundevent_editor.preview.timeline import MINIMAP_HEIGHT, RULER_HEIGHT, TimelineView
from gui.editors.soundevent_editor.preview.transport import TransportBar


class PreviewStrip(QWidget):
    """Compact mode: transport and a first-cycle mini timeline. Hidden while the dock is open."""

    def __init__(self, controller: PreviewController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(1)
        self.transport = TransportBar(controller, full=False, parent=self)
        layout.addWidget(self.transport)
        self.timeline = TimelineView(controller, compact=True, parent=self)
        self.timeline.setFixedHeight(32)
        self.timeline.expand_requested.connect(self.transport.toggle_view_requested)
        layout.addWidget(self.timeline)


class PreviewPanel(QWidget):
    """Full mode for the Preview Timeline dock: every control plus the zoomable timeline."""

    def __init__(self, controller: PreviewController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(1)
        self.transport = TransportBar(controller, full=True, parent=self)
        layout.addWidget(self.transport)
        self.timeline = TimelineView(controller, compact=False, parent=self)
        self.transport.zoom_requested.connect(self.timeline.zoom)
        self.transport.fit_requested.connect(self.timeline.fit)
        self.transport.follow_toggled.connect(self.timeline.set_follow)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(1)
        body.addWidget(self.timeline, 1)
        self.meter = OutputMeter(controller, RULER_HEIGHT, MINIMAP_HEIGHT, self)
        body.addWidget(self.meter)
        layout.addLayout(body, 1)

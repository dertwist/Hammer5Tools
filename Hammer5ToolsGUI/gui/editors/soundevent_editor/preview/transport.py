"""Transport toolbar shared by the compact strip and the Preview Timeline dock."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QSpinBox, QToolButton, QWidget

from gui.editors.soundevent_editor.preview.controller import PreviewController
from gui.editors.soundevent_editor.soundevent_player import play_soundevent
from gui.other.cs2_netcon import CS2Netcon
from gui.widgets import require_cs2

ICONS = {
    "first": ":/valve_common/icons/tools/common/control_first.png",
    "play": ":/valve_common/icons/tools/common/control_play.png",
    "pause": ":/valve_common/icons/tools/common/control_pause.png",
    "stop": ":/valve_common/icons/tools/common/control_stop.png",
    "reroll": ":/valve_common/icons/tools/common/refresh.png",
    "listener": ":/icons/icons/player_character.png",
    "zoom_in": ":/valve_common/icons/tools/common/zoom_in.png",
    "zoom_out": ":/valve_common/icons/tools/common/zoom_out.png",
    "expand": ":/icons/open_in_full_24dp.svg",
    "collapse": ":/icons/bottom_panel_close_24dp.svg",
}
ROW_HEIGHT = 22


def format_time(seconds: float) -> str:
    minutes, rest = divmod(max(seconds, 0.0), 60)
    return f"{int(minutes):02d}:{rest:06.3f}"


def tool_button(parent: QWidget, icon: str, tip: str, text: str = "", checkable: bool = False) -> QToolButton:
    button = QToolButton(parent)
    button.setIcon(QIcon(ICONS[icon]))
    button.setIconSize(QSize(14, 14))
    button.setFixedHeight(ROW_HEIGHT)
    button.setToolTip(tip)
    button.setAutoRaise(True)
    button.setCheckable(checkable)
    if text:
        button.setText(text)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    return button


def _separator(parent: QWidget) -> QFrame:
    line = QFrame(parent)
    line.setFrameShape(QFrame.Shape.VLine)
    line.setProperty("h5Component", "soundeventPreviewSeparator")
    line.setFixedHeight(14)
    return line


class TransportBar(QWidget):
    """|< Play Stop  time  Seed  Pos ... [message]  (full: Zoom - + Fit Follow)  Expand/Collapse."""

    toggle_view_requested = Signal()
    position_requested = Signal()
    zoom_requested = Signal(float)
    fit_requested = Signal()
    follow_toggled = Signal(bool)

    def __init__(self, controller: PreviewController, full: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 1, 0, 1)
        row.setSpacing(1)

        first = tool_button(self, "first", "Rewind to 0")
        first.clicked.connect(lambda: controller.seek(0.0))
        self.play_button = tool_button(self, "play", "Play / pause (Space)")
        self.play_button.clicked.connect(controller.toggle)
        stop = tool_button(self, "stop", "Stop and rewind")
        stop.clicked.connect(controller.stop)
        self.time_label = QLabel(self)
        self.time_label.setProperty("h5Component", "soundeventPreviewTime")
        self.time_label.setMinimumWidth(118)
        for widget in (first, self.play_button, stop, self.time_label):
            row.addWidget(widget)
        row.addWidget(_separator(self))

        self.seed_spin = QSpinBox(self)
        self.seed_spin.setPrefix("seed ")
        self.seed_spin.setFixedSize(96, ROW_HEIGHT)
        self.seed_spin.setRange(1, 999_999)
        self.seed_spin.setValue(controller.seed)
        self.seed_spin.setToolTip("Random seed for volume/pitch ranges, track picks, retrigger intervals and random positions")
        self.seed_spin.valueChanged.connect(controller.set_seed)
        row.addWidget(self.seed_spin)
        reroll = tool_button(self, "reroll", "New random seed")
        reroll.clicked.connect(controller.reroll)
        row.addWidget(reroll)
        if full:
            each = QToolButton(self)
            each.setFixedHeight(ROW_HEIGHT)
            each.setText("auto")
            each.setCheckable(True)
            each.setAutoRaise(True)
            each.setChecked(controller.reroll_on_play)
            each.setToolTip("New seed every time playback starts from 0")
            each.toggled.connect(lambda checked: setattr(controller, "reroll_on_play", checked))
            row.addWidget(each)
        row.addWidget(_separator(self))

        self.position_button = tool_button(self, "listener", "Play position (listener)", text=" ")
        self.position_button.clicked.connect(self.position_requested)
        row.addWidget(self.position_button)

        self.message_label = QLabel(self)
        self.message_label.setProperty("h5Component", "soundeventPreviewMessage")
        row.addWidget(self.message_label, 1)

        if full:
            row.addWidget(_separator(self))
            zoom_out = tool_button(self, "zoom_out", "Zoom out (wheel)")
            zoom_out.clicked.connect(lambda: self.zoom_requested.emit(1.25))
            zoom_in = tool_button(self, "zoom_in", "Zoom in (wheel)")
            zoom_in.clicked.connect(lambda: self.zoom_requested.emit(0.8))
            fit = QToolButton(self)
            fit.setFixedHeight(ROW_HEIGHT)
            fit.setText("Fit")
            fit.setAutoRaise(True)
            fit.setToolTip("Fit the first cycle (double-click the timeline)")
            fit.clicked.connect(self.fit_requested)
            follow = QToolButton(self)
            follow.setFixedHeight(ROW_HEIGHT)
            follow.setText("Follow")
            follow.setCheckable(True)
            follow.setChecked(True)
            follow.setAutoRaise(True)
            follow.setToolTip("Scroll with the playhead")
            follow.toggled.connect(self.follow_toggled)
            for widget in (zoom_out, zoom_in, fit, follow):
                row.addWidget(widget)
            row.addWidget(_separator(self))

        cs2_play = tool_button(self, "play", "Play the saved, compiled event in CS2 (console)")
        cs2_play.clicked.connect(lambda: controller.event_name and play_soundevent(controller.event_name))
        cs2_stop = tool_button(self, "stop", "Stop all sound events in CS2")
        cs2_stop.clicked.connect(lambda: require_cs2("stop sound events") and CS2Netcon.send("snd_sos_stop_all_soundevents"))
        cs2_label = QLabel("CS2", self)
        cs2_label.setToolTip("In-game playback through the CS2 console")
        for widget in (cs2_label, cs2_play, cs2_stop):
            row.addWidget(widget)
        row.addWidget(_separator(self))

        view = tool_button(self, "collapse" if full else "expand", "Collapse to the strip (F11)" if full else "Expand to the timeline dock (F11)")
        view.clicked.connect(self.toggle_view_requested)
        row.addWidget(view)

        controller.playing_changed.connect(lambda playing: self.play_button.setIcon(QIcon(ICONS["pause" if playing else "play"])))
        controller.playhead_changed.connect(self._update_time)
        controller.schedule_changed.connect(lambda _schedule: self._update_time(controller.position))
        controller.seed_changed.connect(self._sync_seed)
        controller.message_changed.connect(self._on_message)
        controller.listener_changed.connect(self._update_position)
        self._update_position(controller.listener)
        self._update_time(0.0)

    def _update_time(self, seconds: float) -> None:
        schedule = self._controller.schedule
        total = "inf" if schedule and schedule["infinite"] else format_time(self._controller.duration())
        self.time_label.setText(f"{format_time(seconds)} / {total}")

    def _sync_seed(self, seed: int) -> None:
        self.seed_spin.blockSignals(True)
        self.seed_spin.setValue(seed)
        self.seed_spin.blockSignals(False)

    def _on_message(self, text: str) -> None:
        self.message_label.setText(self.message_label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 360))
        self.message_label.setToolTip(text)

    def _update_position(self, position) -> None:
        self.position_button.setText("{:.0f} {:.0f} {:.0f}".format(*position))

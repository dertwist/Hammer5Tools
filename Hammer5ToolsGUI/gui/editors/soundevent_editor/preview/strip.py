"""Compact preview strip under the property editor: transport, seed, play position and a mini timeline."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSpinBox, QToolButton, QVBoxLayout, QWidget

from gui.editors.soundevent_editor.preview.controller import PreviewController
from gui.editors.soundevent_editor.preview.position_window import PlayPositionWindow
from gui.editors.soundevent_editor.preview.timeline import TimelineView

PLAY_ICON = ":/valve_common/icons/tools/common/control_play.png"
PAUSE_ICON = ":/valve_common/icons/tools/common/control_pause.png"
STOP_ICON = ":/valve_common/icons/tools/common/control_stop.png"


def _format_time(seconds: float) -> str:
    minutes, rest = divmod(max(seconds, 0.0), 60)
    return f"{int(minutes)}:{rest:05.2f}"


class PreviewStrip(QWidget):
    """112 px strip; Expand toggles the full "Preview Timeline" dock."""

    expand_requested = Signal()

    def __init__(self, controller: PreviewController, in_game_widget: QWidget | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._position_window: PlayPositionWindow | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(3)

        row = QHBoxLayout()
        row.setSpacing(4)
        self.play_button = self._tool(PLAY_ICON, "Play / pause the local preview (Space in the timeline)")
        self.play_button.clicked.connect(controller.toggle)
        self.stop_button = self._tool(STOP_ICON, "Stop and rewind")
        self.stop_button.clicked.connect(controller.stop)
        self.time_label = QLabel(_format_time(0), self)
        self.time_label.setMinimumWidth(110)
        row.addWidget(self.play_button)
        row.addWidget(self.stop_button)
        row.addWidget(self.time_label)

        row.addWidget(QLabel("Seed", self))
        self.seed_spin = QSpinBox(self)
        self.seed_spin.setRange(1, 999_999)
        self.seed_spin.setValue(controller.seed)
        self.seed_spin.setToolTip("Random seed for volume/pitch ranges, track picks and retrigger intervals")
        self.seed_spin.valueChanged.connect(controller.set_seed)
        row.addWidget(self.seed_spin)
        reroll = QToolButton(self)
        reroll.setText("\u21bb")
        reroll.setToolTip("New random seed")
        reroll.clicked.connect(lambda: self.seed_spin.setValue(controller.reroll()))
        row.addWidget(reroll)

        self.position_button = QPushButton(self)
        self.position_button.setProperty("h5Component", "legacyButton")
        self.position_button.setToolTip("Listener position used for distance and panning")
        self.position_button.clicked.connect(self._open_position_window)
        row.addWidget(self.position_button)

        self.message_label = QLabel(self)
        self.message_label.setProperty("h5Component", "soundeventPreviewMessage")
        self.message_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.message_label, 1)

        expand = QPushButton("Expand", self)
        expand.setProperty("h5Component", "legacyButton")
        expand.setToolTip("Show the full Preview Timeline dock")
        expand.clicked.connect(self.expand_requested)
        row.addWidget(expand)
        layout.addLayout(row)

        self.timeline = TimelineView(controller, compact=True, parent=self)
        self.timeline.setFixedHeight(48)
        layout.addWidget(self.timeline)

        if in_game_widget is not None:
            toggle = QToolButton(self)
            toggle.setText("In-game (CS2)")
            toggle.setCheckable(True)
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            toggle.setArrowType(Qt.ArrowType.RightArrow)
            toggle.setAutoRaise(True)
            in_game_widget.setVisible(False)

            def on_toggle(checked: bool) -> None:
                toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
                in_game_widget.setVisible(checked)

            toggle.toggled.connect(on_toggle)
            layout.addWidget(toggle)
            layout.addWidget(in_game_widget)

        controller.playing_changed.connect(self._on_playing)
        controller.playhead_changed.connect(self._update_time)
        controller.schedule_changed.connect(lambda _schedule: self._update_time(controller.position))
        controller.message_changed.connect(self._on_message)
        controller.listener_changed.connect(self._update_position_button)
        self._update_position_button(controller.listener)

    def _tool(self, icon: str, tip: str) -> QToolButton:
        button = QToolButton(self)
        button.setIcon(QIcon(icon))
        button.setToolTip(tip)
        button.setAutoRaise(True)
        return button

    def _on_playing(self, playing: bool) -> None:
        self.play_button.setIcon(QIcon(PAUSE_ICON if playing else PLAY_ICON))

    def _update_time(self, seconds: float) -> None:
        schedule = self._controller.schedule
        total = "\u221e" if schedule and schedule["infinite"] else _format_time(self._controller.duration())
        self.time_label.setText(f"{_format_time(seconds)} / {total}")

    def _on_message(self, text: str) -> None:
        self.message_label.setText(self.message_label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 420))
        self.message_label.setToolTip(text)

    def _update_position_button(self, position) -> None:
        self.position_button.setText("Pos {:.0f} {:.0f} {:.0f} \u2026".format(*position))

    def _open_position_window(self) -> None:
        if self._position_window is None:
            self._position_window = PlayPositionWindow(self._controller, self.window())
        self._position_window.show()
        self._position_window.raise_()

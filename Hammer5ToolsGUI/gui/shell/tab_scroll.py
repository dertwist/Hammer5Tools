"""Mouse wheel over a tab bar scrolls the tab row instead of switching tabs."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QTabBar, QToolButton


class WheelScrollsTabs(QObject):
    def eventFilter(self, bar, event):
        if event.type() != QEvent.Wheel:
            return False
        delta = event.angleDelta().y() or event.angleDelta().x()
        # Qt names the overflow arrows of a QTabBar ScrollLeftButton / ScrollRightButton.
        name = "ScrollLeftButton" if delta > 0 else "ScrollRightButton"
        button = bar.findChild(QToolButton, name)
        if delta and button is not None and button.isVisible() and button.isEnabled():
            button.click()
        return True


def scroll_tabs_on_wheel(bar: QTabBar) -> None:
    bar.installEventFilter(WheelScrollsTabs(bar))

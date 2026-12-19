"""Give parentless modal dialogs the main window as their owner.

A modal dialog without a parent disables the main window but is not owned by it. If it opens
while another program is in front, Windows leaves it in the background, and returning to the
app brings the disabled main window above it: the window then ignores every click and drag.
An owned dialog always stays above its owner and comes back with it.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QDialog


class _ModalOwner(QObject):
    def __init__(self, app, main_window):
        super().__init__(app)
        self.main_window = main_window

    def eventFilter(self, watched, event):
        if (
            event.type() == QEvent.Show
            and isinstance(watched, QDialog)
            and watched.isWindow()
            and watched is not self.main_window
            and watched.isModal()
            and watched.parentWidget() is None
        ):
            handle, owner = watched.windowHandle(), self.main_window.windowHandle()
            if handle is not None and owner is not None and handle.transientParent() is None:
                handle.setTransientParent(owner)
                watched.raise_()
                watched.activateWindow()
        return False


def install_modal_owner(app, main_window) -> None:
    """Keep every parentless modal dialog above main_window and shown together with it."""
    app.installEventFilter(_ModalOwner(app, main_window))

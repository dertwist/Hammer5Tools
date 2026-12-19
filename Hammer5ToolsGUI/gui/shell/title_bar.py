"""Compact title bar on Windows: app icon, editor tabs and window buttons share the caption row.

The native caption is removed (WM_NCCALCSIZE) while the window keeps its native side and
bottom frame, so resizing, snapping, the animations and the shadow stay native.
WM_NCHITTEST tells Windows where the row drags the window and where the edges resize it.
"""

from __future__ import annotations

import ctypes

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QSizePolicy, QToolButton, QWidget

WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
HTCLIENT, HTCAPTION = 1, 2
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT, HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = range(10, 18)
EDGE = 6  # resize border, logical pixels
DRAG_PROPERTY = "titleBarDragArea"

# Segoe MDL2 Assets glyphs
GLYPH_MINIMIZE, GLYPH_MAXIMIZE, GLYPH_RESTORE, GLYPH_CLOSE = "\ue921", "\ue922", "\ue923", "\ue8bb"


def install_title_bar(window) -> None:
    """Put the icon left of the editor tabs and the window buttons right of them."""
    tabs = window.ui.MainWindowTools_tabs

    left = QWidget()
    left.setProperty(DRAG_PROPERTY, True)
    left_layout = QHBoxLayout(left)
    left_layout.setContentsMargins(4, 0, 6, 0)
    icon = QLabel()
    icon.setProperty(DRAG_PROPERTY, True)
    icon.setPixmap(window.windowIcon().pixmap(16, 16))
    icon.setAlignment(Qt.AlignCenter)
    left_layout.addWidget(icon)
    tabs.setCornerWidget(left, Qt.TopLeftCorner)

    right = QWidget()
    right.setProperty(DRAG_PROPERTY, True)
    right_layout = QHBoxLayout(right)
    right_layout.setContentsMargins(0, 0, 0, 0)
    right_layout.setSpacing(0)
    buttons = {}
    for name, glyph, slot in (
        ("titleBarMinimize", GLYPH_MINIMIZE, window.showMinimized),
        ("titleBarMaximize", GLYPH_MAXIMIZE, lambda: window.showNormal() if window.isMaximized() else window.showMaximized()),
        ("titleBarClose", GLYPH_CLOSE, window.close),
    ):
        button = QToolButton()
        button.setObjectName(name)
        button.setText(glyph)
        button.setFocusPolicy(Qt.NoFocus)
        button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        button.clicked.connect(slot)
        right_layout.addWidget(button)
        buttons[name] = button
    tabs.setCornerWidget(right, Qt.TopRightCorner)
    window.centralWidget().setProperty(DRAG_PROPERTY, True)
    tabs.setProperty(DRAG_PROPERTY, True)

    window._title_bar = _TitleBar(window, buttons["titleBarMaximize"])
    window._corner_align = _CornerAlign(tabs.tabBar(), (left, right))


def hit_test(window, pos: QPoint) -> int:
    """The WM_NCHITTEST answer for a client point; the native frame handles the other edges."""
    if pos.y() < EDGE and not (window.isMaximized() or window.isFullScreen()):
        if pos.x() < EDGE:
            return HTTOPLEFT
        return HTTOPRIGHT if pos.x() >= window.width() - EDGE else HTTOP
    return HTCAPTION if _is_drag_area(window, pos) else HTCLIENT


def _is_drag_area(window, pos: QPoint) -> bool:
    bar = window.ui.MainWindowTools_tabs.tabBar()
    if pos.y() >= bar.mapTo(window, QPoint(0, bar.height())).y():
        return False
    child = window.childAt(pos)
    if child is bar:
        return bar.tabAt(bar.mapFrom(window, pos)) < 0
    return child is None or child.property(DRAG_PROPERTY) is True


class _CornerAlign(QObject):
    """Pins the corner widgets to the tab row's top and height; QTabWidget offsets them otherwise."""

    def __init__(self, bar, corners):
        super().__init__(bar)
        self.bar = bar
        self.corners = corners
        for widget in (bar, *corners):
            widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Move, QEvent.Resize):
            top, height = self.bar.y(), self.bar.height() - 1  # leave the pane's top border line visible
            for corner in self.corners:
                if corner.y() != top or corner.height() != height:
                    corner.setGeometry(corner.x(), top, corner.width(), height)
        return False


class _TitleBar(QObject):
    def __init__(self, window, maximize_button: QToolButton):
        super().__init__(window)
        self.window = window
        self.maximize_button = maximize_button
        self.native_filter = _NativeFilter(window)
        window.installEventFilter(self)
        QApplication.instance().installNativeEventFilter(self.native_filter)
        window.destroyed.connect(lambda: QApplication.instance().removeNativeEventFilter(self.native_filter))

    def eventFilter(self, watched, event):
        # Qt recreates the native window (e.g. when the first GL viewport appears).
        if event.type() in (QEvent.WinIdChange, QEvent.Show):
            self.native_filter.hwnd = int(self.window.winId())
            SWP_FRAMECHANGED_ONLY = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # no size, move, z-order, activate
            ctypes.windll.user32.SetWindowPos(self.native_filter.hwnd, 0, 0, 0, 0, 0, SWP_FRAMECHANGED_ONLY)
        elif event.type() == QEvent.WindowStateChange:
            self.maximize_button.setText(GLYPH_RESTORE if self.window.isMaximized() else GLYPH_MAXIMIZE)
        return False


class _NativeFilter(QAbstractNativeEventFilter):
    """Keeps the native left, right and bottom frame and removes only the caption.

    A frameless window resizes badly (the content lags and smears behind a dragged edge,
    worst with the GL-backed main window); with the native frame Windows resizes it as usual.
    Qt 6.6+ reads the changed caption height back from the window and client rects.
    """

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.hwnd = None  # set from Qt events; calling winId() in here would recurse while the window is created

    def nativeEventFilter(self, event_type, message):
        from ctypes import wintypes  # Windows only; this module is imported on every platform

        msg = wintypes.MSG.from_address(int(message))
        hwnd = self.hwnd
        if msg.message not in (WM_NCCALCSIZE, WM_NCHITTEST) or hwnd is None or (msg.hWnd or 0) != hwnd:
            return False, 0
        user32 = ctypes.windll.user32
        user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.DefWindowProcW.restype = wintypes.LPARAM
        if msg.message == WM_NCHITTEST:
            native = user32.DefWindowProcW(hwnd, msg.message, msg.wParam, msg.lParam)
            if native != HTCLIENT:
                return True, native
            return True, hit_test(self.window, self.window.mapFromGlobal(QCursor.pos()))
        rect = wintypes.RECT.from_address(msg.lParam)  # rgrc[0] when wParam is set, else the RECT itself
        top = rect.top
        result = user32.DefWindowProcW(hwnd, msg.message, msg.wParam, msg.lParam)
        rect.top = top
        if user32.IsZoomed(hwnd):
            # A maximized window overhangs the monitor by its frame; keep the top row on screen.
            dpi = user32.GetDpiForWindow(hwnd)
            rect.top += user32.GetSystemMetricsForDpi(33, dpi) + user32.GetSystemMetricsForDpi(92, dpi)
        return True, result

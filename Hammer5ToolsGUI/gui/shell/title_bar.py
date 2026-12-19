"""Compact title bar on Windows: app icon, main menu and editor tabs share the caption row.

The native caption is removed (WM_NCCALCSIZE) while the window keeps its thick frame and
caption styles, so snapping, the minimize/maximize animations and the shadow still work.
WM_NCHITTEST tells Windows where the row drags the window and where the edges resize it.
"""

from __future__ import annotations

import ctypes

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMenuBar, QToolButton, QWidget

WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
HTCLIENT, HTCAPTION = 1, 2
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT, HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = range(10, 18)
EDGE = 6  # resize border, logical pixels
DRAG_PROPERTY = "titleBarDragArea"

# Segoe MDL2 Assets glyphs
GLYPH_MINIMIZE, GLYPH_MAXIMIZE, GLYPH_RESTORE, GLYPH_CLOSE = "\ue921", "\ue922", "\ue923", "\ue8bb"


def install_title_bar(window, menu_bar: QMenuBar) -> None:
    """Put the icon and ``menu_bar`` left of the editor tabs and the window buttons right of them."""
    tabs = window.ui.MainWindowTools_tabs

    left = QWidget()
    left.setProperty(DRAG_PROPERTY, True)
    left_layout = QHBoxLayout(left)
    left_layout.setContentsMargins(4, 0, 6, 0)
    icon = QLabel()
    icon.setProperty(DRAG_PROPERTY, True)
    icon.setPixmap(window.windowIcon().pixmap(16, 16))
    left_layout.addWidget(icon)
    left_layout.addWidget(menu_bar)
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
        button.clicked.connect(slot)
        right_layout.addWidget(button)
        buttons[name] = button
    tabs.setCornerWidget(right, Qt.TopRightCorner)
    window.centralWidget().setProperty(DRAG_PROPERTY, True)
    tabs.setProperty(DRAG_PROPERTY, True)

    window.setWindowFlag(Qt.FramelessWindowHint, True)
    window._title_bar = _TitleBar(window, buttons["titleBarMaximize"])


def hit_test(window, pos: QPoint) -> int:
    """The WM_NCHITTEST answer for ``pos`` in window coordinates."""
    if not (window.isMaximized() or window.isFullScreen()):
        horizontal = HTLEFT if pos.x() < EDGE else HTRIGHT if pos.x() >= window.width() - EDGE else 0
        if pos.y() < EDGE:
            return {HTLEFT: HTTOPLEFT, HTRIGHT: HTTOPRIGHT}.get(horizontal, HTTOP)
        if pos.y() >= window.height() - EDGE:
            return {HTLEFT: HTBOTTOMLEFT, HTRIGHT: HTBOTTOMRIGHT}.get(horizontal, HTBOTTOM)
        if horizontal:
            return horizontal
    return HTCAPTION if _is_drag_area(window, pos) else HTCLIENT


def _is_drag_area(window, pos: QPoint) -> bool:
    bar = window.ui.MainWindowTools_tabs.tabBar()
    if pos.y() >= bar.mapTo(window, QPoint(0, bar.height())).y():
        return False
    child = window.childAt(pos)
    if child is bar:
        return bar.tabAt(bar.mapFrom(window, pos)) < 0
    return child is None or child.property(DRAG_PROPERTY) is True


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
        # Qt recreates the native window (e.g. when the first GL viewport appears), dropping the styles.
        if event.type() in (QEvent.WinIdChange, QEvent.Show):
            self.native_filter.hwnd = int(self.window.winId())
            _restore_frame_styles(self.native_filter.hwnd)
        elif event.type() == QEvent.WindowStateChange:
            self.maximize_button.setText(GLYPH_RESTORE if self.window.isMaximized() else GLYPH_MAXIMIZE)
        return False


class _NativeFilter(QAbstractNativeEventFilter):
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
        if msg.message == WM_NCHITTEST:
            return True, hit_test(self.window, self.window.mapFromGlobal(QCursor.pos()))
        if msg.wParam and ctypes.windll.user32.IsZoomed(hwnd):
            # A maximized window overhangs the monitor by its frame; keep the client area on screen.
            user32 = ctypes.windll.user32
            dpi = user32.GetDpiForWindow(hwnd)
            frame = user32.GetSystemMetricsForDpi(32, dpi) + user32.GetSystemMetricsForDpi(92, dpi)
            rect = wintypes.RECT.from_address(msg.lParam)
            rect.left += frame
            rect.top += frame
            rect.right -= frame
            rect.bottom -= frame
        # WVR_REDRAW: without it Windows copies the old client pixels on resize and the content drifts.
        return True, 0x0300 if msg.wParam else 0


def _restore_frame_styles(hwnd: int) -> None:
    user32 = ctypes.windll.user32
    GWL_STYLE = -16
    WS_FRAME = 0x00040000 | 0x00C00000 | 0x00020000 | 0x00010000 | 0x00080000  # thick frame, caption, min, max, system menu
    user32.SetWindowLongW(hwnd, GWL_STYLE, user32.GetWindowLongW(hwnd, GWL_STYLE) | WS_FRAME)
    margins = (ctypes.c_int * 4)(0, 0, 1, 0)  # a 1px DWM frame keeps the shadow
    ctypes.windll.dwmapi.DwmExtendFrameIntoClientArea(hwnd, margins)
    SWP_FRAMECHANGED_ONLY = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # no size, move, z-order, activate
    user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_FRAMECHANGED_ONLY)

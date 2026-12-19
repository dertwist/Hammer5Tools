"""The main window's menu bar shows the menus of the active editor tab.

Editors keep building their own menu bars, which are hidden here; the main bar borrows
those menus instead of copying their actions, so every shortcut keeps exactly one owner.

Qt ignores the shortcuts of an action whose only widget is a hidden menu bar. The
borrowed menus are what keep them working, through this visible bar, so the bar is
refilled whenever the active tab, document or focus changes.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QMenu, QMenuBar, QWidget


def build_menu_bar(window) -> QMenuBar:
    """Create the menu bar for ``window`` (the MainWindow); the caller places it."""
    bar = QMenuBar(window)

    def refresh(*_args) -> None:
        # Refilling while a menu is open would close the menu under the cursor.
        if QApplication.activePopupWidget() is None:
            fill_editor_menus(bar, current_page(window))
            bar.setVisible(bool(bar.actions()))  # an empty bar would leave a gap in the title row

    # Deferred: a tab's editor is built by an earlier currentChanged slot.
    window.ui.MainWindowTools_tabs.currentChanged.connect(lambda _index: QTimer.singleShot(0, refresh))
    QApplication.instance().focusChanged.connect(refresh)
    QTimer.singleShot(0, refresh)
    return bar


def current_page(window) -> QWidget | None:
    return window.ui.MainWindowTools_tabs.currentWidget()


def fill_editor_menus(target: QMenuBar | QMenu, page: QWidget | None) -> None:
    """Hide the menu bars embedded in ``page`` and show the active one's menus in ``target``.

    The active bar is the one whose owner (an editor, or one SmartProp document) is shown.
    """
    wanted = []
    for bar in tab_menu_bars(page):
        bar.hide()
        owner = bar.parentWidget()
        if owner is None or not owner.isVisible():
            continue
        # QAction.menu() hands the menu's ownership to Python in PySide6, which then
        # deletes the editor's own menu; match the bar's direct child menus instead.
        submenu_actions = {child.menuAction() for child in bar.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)}
        wanted.extend(action for action in bar.actions() if action in submenu_actions)
    if target.actions() == wanted:
        return
    for action in target.actions():
        target.removeAction(action)
    for action in wanted:
        target.addAction(action)


def tab_menu_bars(page: QWidget | None) -> list[QMenuBar]:
    """Menu bars embedded in the tab page; bars of separate dialogs are left alone."""
    if page is None:
        return []
    return [bar for bar in page.findChildren(QMenuBar) if bar.window() is page.window()]

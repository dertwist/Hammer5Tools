"""The main window's menu bar: File, Edit, View, Editor, Tools, Editors and Help.

The bar is fixed; only Editor follows the active tab. It borrows the menus of the
tab's own visible menu bar instead of copying their actions, so every shortcut
keeps exactly one owner. For the same reason the items here carry no shortcuts.
"""

from __future__ import annotations

import os
import webbrowser

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QMenu, QMenuBar, QWidget

GITHUB_URL = "https://github.com/dertwist/Hammer5Tools"

OPENERS = {
    ".vsmart": "open_file_in_smartprop",
    ".vsndevts": "open_file_in_soundevent",
    ".vsnap": "open_file_in_vsnap",
}


def build_menu_bar(window) -> QMenuBar:
    """Create the menu bar for ``window`` (the MainWindow) and install it."""
    bar = QMenuBar(window)

    file_menu = bar.addMenu("&File")
    file_menu.addAction("Open...", lambda: open_file(window))
    file_menu.addAction("Save all", lambda: save_all(window))
    file_menu.addSeparator()
    file_menu.addAction("Exit", window.exit_application)

    edit_menu = bar.addMenu("&Edit")
    undo = edit_menu.addAction("Undo")
    redo = edit_menu.addAction("Redo")
    undo.triggered.connect(lambda: _with_stack(window, lambda stack: stack.undo()))
    redo.triggered.connect(lambda: _with_stack(window, lambda stack: stack.redo()))
    edit_menu.addSeparator()
    edit_menu.addAction("Preferences...", window.open_preferences_dialog)
    edit_menu.aboutToShow.connect(lambda: _refresh_undo(window, undo, redo))

    view_menu = bar.addMenu("&View")
    full_screen = view_menu.addAction("Full screen")
    full_screen.setCheckable(True)
    full_screen.toggled.connect(lambda on: window.showFullScreen() if on else window.showNormal())
    view_menu.aboutToShow.connect(lambda: full_screen.setChecked(window.isFullScreen()))

    editor_menu = bar.addMenu("E&ditor")
    editor_menu.aboutToShow.connect(lambda: fill_editor_menu(editor_menu, current_page(window)))

    tools_menu = bar.addMenu("&Tools")
    tools_menu.addAction("Launch Workshop Tools", window.addon_selector.launch)
    tools_menu.addSeparator()
    tools_menu.addAction("Map Builder", window.open_mapbuilder_dialog)
    tools_menu.addAction("Git Sync", lambda: window.git.sync())
    tools_menu.addSeparator()
    for label, slot in window.utility_actions():
        if label is None:
            tools_menu.addSeparator()
        else:
            tools_menu.addAction(label, slot)

    editors_menu = bar.addMenu("Edito&rs")
    editors_menu.aboutToShow.connect(lambda: fill_editors_menu(editors_menu, window.ui.MainWindowTools_tabs))

    help_menu = bar.addMenu("&Help")
    help_menu.addAction("Check for updates...", window.trigger_update_check)
    help_menu.addAction("Documentation and guides...", window.open_about)
    help_menu.addSeparator()
    help_menu.addAction("Discord community", window.open_discord)
    help_menu.addAction("GitHub repository", lambda: webbrowser.open(GITHUB_URL))

    window.setMenuBar(bar)
    return bar


def current_page(window) -> QWidget | None:
    return window.ui.MainWindowTools_tabs.currentWidget()


def current_editor(window):
    """The editor object of the active tab, or None when the tab has none built."""
    page = current_page(window)
    for slot in window._editor_slots():
        if slot.page is page:
            return getattr(window, slot.attr, None)
    return None


def fill_editor_menu(menu: QMenu, page: QWidget | None) -> None:
    """Show the menus of the active tab's own visible menu bar as submenus."""
    for action in menu.actions():
        menu.removeAction(action)
    bars = [bar for bar in page.findChildren(QMenuBar) if bar.isVisible()] if page is not None else []
    for bar in bars:
        # QAction.menu() hands the menu's ownership to Python in PySide6, which then
        # deletes the editor's own menu; match the bar's direct child menus instead.
        submenu_actions = {child.menuAction() for child in bar.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)}
        for action in bar.actions():
            if action in submenu_actions:
                menu.addAction(action)
    if not menu.actions():
        menu.addAction("No actions for this editor").setEnabled(False)


def fill_editors_menu(menu: QMenu, tabs) -> None:
    """One item per tab, in tab order; the active tab is checked."""
    menu.clear()
    for index in range(tabs.count()):
        action = menu.addAction(tabs.tabIcon(index), tabs.tabText(index))
        action.setCheckable(True)
        action.setChecked(index == tabs.currentIndex())
        action.triggered.connect(lambda _=False, i=index: tabs.setCurrentIndex(i))


def open_file(window) -> None:
    patterns = " ".join(f"*{extension}" for extension in OPENERS)
    path, _ = QFileDialog.getOpenFileName(window, "Open", "", f"Source documents ({patterns})")
    if path:
        open_path(window, path)


def open_path(window, path: str) -> bool:
    """Open ``path`` in the editor its extension belongs to; False for an unknown type."""
    opener = OPENERS.get(os.path.splitext(path)[1].lower())
    if opener is None:
        return False
    getattr(window, opener)(path)
    return True


def save_all(window) -> None:
    for _editor, _file, save in window.collect_unsaved_files():
        save()


def _undo_stack(window):
    editor = current_editor(window)
    # SmartProp keeps one stack per open document; its window-level stack is unused.
    get_document = getattr(editor, "get_current_document", None)
    if get_document is not None:
        editor = get_document()
    return getattr(editor, "undo_stack", None)


def _with_stack(window, action) -> None:
    stack = _undo_stack(window)
    if stack is not None:
        action(stack)


def _refresh_undo(window, undo, redo) -> None:
    stack = _undo_stack(window)
    undo.setEnabled(stack is not None and stack.canUndo())
    redo.setEnabled(stack is not None and stack.canRedo())
    undo_text = stack.undoText() if stack is not None else ""
    redo_text = stack.redoText() if stack is not None else ""
    undo.setText(f"Undo {undo_text}" if undo_text else "Undo")
    redo.setText(f"Redo {redo_text}" if redo_text else "Redo")

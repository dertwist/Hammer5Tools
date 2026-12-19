"""The main window menu bar: Editor borrows the active tab's menus, Editors lists tabs."""

import sys
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QMenuBar, QTabWidget, QVBoxLayout, QWidget

app = QApplication.instance() or QApplication(sys.argv)

from gui.shell import menu_bar  # noqa: E402
from gui.shell.editors import EditorSlot  # noqa: E402


def _page_with_menu_bar(*titles):
    page = QWidget()
    layout = QVBoxLayout(page)
    bar = QMenuBar(page)
    layout.setMenuBar(bar)
    menus = [bar.addMenu(title) for title in titles]
    menus[0].addAction("Save")
    page.show()
    return page, menus


def test_editor_menu_borrows_the_tab_menus_without_copying_actions():
    page, menus = _page_with_menu_bar("File", "Edit")
    editor_menu = QMenu()

    menu_bar.fill_editor_menu(editor_menu, page)

    assert editor_menu.actions() == [m.menuAction() for m in menus]
    assert menus[0].actions()[0].text() == "Save"
    page.close()


def test_refilling_the_editor_menu_keeps_the_tab_menus_alive():
    page, menus = _page_with_menu_bar("File")
    editor_menu = QMenu()

    menu_bar.fill_editor_menu(editor_menu, page)
    menu_bar.fill_editor_menu(editor_menu, page)

    assert editor_menu.actions() == [m.menuAction() for m in menus]
    assert [m.title() for m in menus] == ["File"]
    page.close()


def test_editor_menu_says_so_when_the_tab_has_no_menus():
    editor_menu = QMenu()

    menu_bar.fill_editor_menu(editor_menu, QWidget())

    assert [(a.text(), a.isEnabled()) for a in editor_menu.actions()] == [("No actions for this editor", False)]


def test_editors_menu_lists_tabs_and_switches_to_the_chosen_one():
    tabs = QTabWidget()
    for label in ("SmartProp Editor", "SoundEvent Editor"):
        tabs.addTab(QWidget(), label)
    editors_menu = QMenu()

    menu_bar.fill_editors_menu(editors_menu, tabs)
    editors_menu.actions()[1].trigger()

    assert [a.text() for a in editors_menu.actions()] == ["SmartProp Editor", "SoundEvent Editor"]
    assert tabs.currentIndex() == 1


def test_open_path_routes_by_extension_and_rejects_unknown_types():
    opened = []
    window = SimpleNamespace(
        open_file_in_smartprop=lambda path: opened.append(("smartprop", path)),
        open_file_in_soundevent=lambda path: opened.append(("soundevent", path)),
        open_file_in_vsnap=lambda path: opened.append(("vsnap", path)),
    )

    assert menu_bar.open_path(window, "a/B.VSMART")
    assert menu_bar.open_path(window, "a/sounds.vsndevts")
    assert not menu_bar.open_path(window, "a/model.vmdl")
    assert opened == [("smartprop", "a/B.VSMART"), ("soundevent", "a/sounds.vsndevts")]


def _window_with_editor(editor):
    page = QWidget()
    tabs = QTabWidget()
    tabs.addTab(page, "Editor")
    window = SimpleNamespace(ui=SimpleNamespace(MainWindowTools_tabs=tabs), editor=editor)
    window._editor_slots = lambda: (EditorSlot("editor", "Editor", page),)
    return window


def test_undo_uses_the_current_document_stack_when_the_editor_has_documents():
    document = SimpleNamespace(undo_stack=QUndoStack())
    editor = SimpleNamespace(undo_stack=QUndoStack(), get_current_document=lambda: document)

    assert menu_bar._undo_stack(_window_with_editor(editor)) is document.undo_stack


def test_undo_uses_the_editor_stack_otherwise():
    editor = SimpleNamespace(undo_stack=QUndoStack())

    assert menu_bar._undo_stack(_window_with_editor(editor)) is editor.undo_stack


def test_embedded_menu_bars_are_hidden():
    page, _menus = _page_with_menu_bar("File")
    editor_menu = QMenu()

    menu_bar.fill_editor_menu(editor_menu, page)

    assert page.findChildren(QMenuBar)[0].isHidden()
    page.close()


def test_only_the_shown_document_contributes_its_menus():
    page = QWidget()
    layout = QVBoxLayout(page)
    documents = []
    for title in ("Shown", "Hidden"):
        document = QMainWindow()
        document.menuBar().addMenu(title)
        layout.addWidget(document)
        documents.append(document)
    page.show()
    documents[1].hide()
    editor_menu = QMenu()

    menu_bar.fill_editor_menu(editor_menu, page)

    assert [a.text() for a in editor_menu.actions()] == ["Shown"]
    page.close()


def test_editor_shortcuts_keep_working_once_their_menu_bar_is_hidden():
    window = QMainWindow()
    editor_menu = window.menuBar().addMenu("Editor")
    page, menus = _page_with_menu_bar("File")
    page.setParent(window)
    window.setCentralWidget(page)
    fired = []
    save = menus[0].actions()[0]
    save.setShortcut(QKeySequence("Ctrl+K"))
    save.triggered.connect(lambda: fired.append(True))
    window.show()
    QTest.qWaitForWindowActive(window)

    menu_bar.fill_editor_menu(editor_menu, page)
    QTest.keyClick(window, Qt.Key_K, Qt.ControlModifier)

    assert page.findChildren(QMenuBar)[0].isHidden()
    assert fired == [True]
    window.close()

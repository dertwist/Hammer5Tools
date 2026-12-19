"""The main window menu bar: Editor borrows the active tab's menus."""

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QMenuBar, QVBoxLayout, QWidget

app = QApplication.instance() or QApplication(sys.argv)

from gui.shell import menu_bar  # noqa: E402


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

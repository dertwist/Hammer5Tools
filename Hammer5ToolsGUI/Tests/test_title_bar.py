"""Compact title bar: which points drag the window, resize it, or reach the widgets."""

import sys
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QMenuBar, QTabWidget, QVBoxLayout, QWidget

from gui.shell import title_bar


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


def _window(qapp):
    window = QMainWindow()
    central = QWidget()
    QVBoxLayout(central).addWidget(tabs := QTabWidget())
    window.setCentralWidget(central)
    window.ui = SimpleNamespace(MainWindowTools_tabs=tabs)
    tabs.addTab(QLabel("body"), "Editor")
    menu = QMenuBar()
    menu.addMenu("File")
    title_bar.install_title_bar(window, menu)
    window.resize(800, 300)
    window.show()
    qapp.processEvents()
    return window, tabs.tabBar(), menu


def test_hit_test_regions(qapp):
    window, bar, menu = _window(qapp)
    row_y = bar.mapTo(window, bar.rect().center()).y()

    assert title_bar.hit_test(window, bar.mapTo(window, bar.tabRect(0).center())) == title_bar.HTCLIENT
    assert title_bar.hit_test(window, QPoint(window.width() // 2, row_y)) == title_bar.HTCAPTION
    assert title_bar.hit_test(window, menu.mapTo(window, menu.actionGeometry(menu.actions()[0]).center())) == title_bar.HTCLIENT
    assert title_bar.hit_test(window, QPoint(400, 200)) == title_bar.HTCLIENT
    assert title_bar.hit_test(window, QPoint(1, 150)) == title_bar.HTLEFT
    assert title_bar.hit_test(window, QPoint(window.width() - 1, window.height() - 1)) == title_bar.HTBOTTOMRIGHT
    close = window.findChild(QWidget, "titleBarClose")
    assert title_bar.hit_test(window, close.mapTo(window, close.rect().center())) == title_bar.HTCLIENT
    window.close()


def test_maximized_window_has_no_resize_edges(qapp):
    window, _bar, _menu = _window(qapp)
    window.showMaximized()
    qapp.processEvents()

    assert title_bar.hit_test(window, QPoint(1, 150)) == title_bar.HTCLIENT
    window.close()

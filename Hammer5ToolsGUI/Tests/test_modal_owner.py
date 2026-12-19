from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QMessageBox

from gui.shell.modal_owner import install_modal_owner


def _app():
    return QApplication.instance() or QApplication([])


def test_parentless_modal_dialog_is_owned_by_the_main_window():
    app = _app()
    window = QMainWindow()
    window.show()
    install_modal_owner(app, window)
    owners = []

    def check():
        box = next(w for w in app.topLevelWidgets() if isinstance(w, QMessageBox) and w.isVisible())
        owners.append(box.windowHandle().transientParent() is window.windowHandle())
        box.done(0)

    QTimer.singleShot(50, check)
    QMessageBox.information(None, "Title", "Text")
    assert owners == [True]

    modeless = QDialog()
    modeless.show()
    assert modeless.windowHandle().transientParent() is None  # only modal dialogs get an owner
    modeless.close()
    window.close()

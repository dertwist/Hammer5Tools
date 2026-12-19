import logging
import ctypes
import os
import random
import sys
import time
import webbrowser
from PySide6.QtWidgets import (
    QSystemTrayIcon,
    QMenu,
    QDockWidget,
    QDialog,
    QMainWindow,
    QMessageBox,
    QWidget,
    QApplication,
    QPushButton,
)
from PySide6.QtGui import QAction, QPainter, QColor, QIcon
from PySide6.QtCore import (
    QPropertyAnimation,
    QPoint,
    QFileSystemWatcher,
    QEvent,
    QTimer,
    Qt,
)
from PySide6.QtNetwork import QLocalServer

from gui.shell.ipc_protocol import IPCMessage, IPCCommand
from gui.forms.about.main import AboutDialog
from gui.forms.mapbuilder.main import MapBuilderDialog
from gui.forms.git_sync.controller import GitController, SyncButton
from gui.settings.common import (
    get_cs2_path,
    get_addon_name,
    set_addon_name,
    get_settings_bool,
    set_settings_bool,
    get_settings_value,
    set_settings_value,
    settings,
    get_addon_dir,
    cs2_addons_dir,
    addon_content_dir,
)
from gui.settings.main import PreferencesDialog
from gui.editors.loading_editor.main import LoadingEditorMainWindow
from gui.editors.hotkey_editor.main import HotkeyEditorMainWindow
from gui.forms.create_addon.main import CreateAddonDialog
from gui.other.addon_functions import delete_addon, launch_addon
from gui.updater.check import check_updates, show_update_notification
from gui.forms.export.main import ExportAndImportAddonDialog
from gui.editors.assetgroup_maker.main import BatchCreatorMainWindow
from gui.editors.smartprop_editor.main import SmartPropEditorMainWindow
from gui.editors.soundevent_editor.main import SoundEventEditorMainWindow
from gui.forms.unreal_porter.main import UnrealPorterWidget
from gui.forms.source_porter.main import SourcePorterWidget
from gui.forms.launch_options.main import LaunchOptionsDialog
from gui.common import app_version, default_commands, JsonToKv3, compile as run_compile, apply_title_bar_theme, is_stable_release
from gui.other.addon_validation import validate_addon_structure
from gui.forms.cleanup.main import CleanupDialog
from gui.forms.navmesh_radar import NavMeshRadarDialog
from gui.forms.video_to_texture import VideoToTextureDialog
from gui.forms.quick_create.main import QuickCreateDialog
from gui.widgets import UnsavedFilesDialog, exception_handler
from gui.shell.addon_selector import AddonSelector, PLACEHOLDERS as ADDON_PLACEHOLDERS
from gui.shell.editors import EditorSlot, collect_unsaved, register_builders, teardown
from gui.shell.modal_owner import install_modal_owner
from gui.shell.title_bar import install_title_bar
from gui.shell.tab_scroll import scroll_tabs_on_wheel
from gui.shell.quick_actions import QuickActions
from gui.shell.tabs import insert_tab_after
from gui.shell.tray import TrayIcon, set_docks_visible
from gui.shell.vrad3_cache import cleanup_vrad3_cache
from gui.shell.window_state import WindowStateSaver

log = logging.getLogger(__name__)

INSTANCE_KEY = "Hammer5ToolsIPC"

def activate_existing_window(hwnd):
    SW_RESTORE = 9
    ctypes.windll.user32.ShowWindow(hwnd, SW_RESTORE)
    ctypes.windll.user32.UpdateWindow(hwnd)
    ctypes.windll.user32.SetForegroundWindow(hwnd)

def restore_window(hwnd):
    SW_NORMAL = 1
    SW_RESTORE = 9
    SW_SHOW = 5
    ctypes.windll.user32.ShowWindow(hwnd, SW_NORMAL)
    time.sleep(0.1)
    ctypes.windll.user32.ShowWindow(hwnd, SW_RESTORE)
    ctypes.windll.user32.ShowWindow(hwnd, SW_SHOW)
    ctypes.windll.user32.SetForegroundWindow(hwnd)
    ctypes.windll.user32.BringWindowToTop(hwnd)
    ctypes.windll.user32.SwitchToThisWindow(hwnd, True)

class AlternatingMenu(QMenu):
    """QMenu with alternating row backgrounds (QMenu items aren't view rows,
    so this can't be done via stylesheet). Paints a subtle band over odd,
    non-separator rows on top of the normal render."""
    ALT_COLOR = QColor(255, 255, 255, 14)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        row = 0
        for action in self.actions():
            if action.isSeparator():
                continue
            if row % 2 == 1:
                painter.fillRect(self.actionGeometry(action), self.ALT_COLOR)
            row += 1


class MainWindow(QMainWindow):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.window_state = WindowStateSaver(self, settings)

        from gui.ui_main import Ui_MainWindow
        self.ui = Ui_MainWindow()
        self.ui.setupUi(self)
        apply_title_bar_theme(self)

        self.preferences_dialog = None
        self._pending_update = None
        # Editors are built on first tab activation: every live widget makes an
        # app-wide stylesheet repolish (live theme switching) superlinearly
        # slower, so tabs nobody looked at stay empty.
        self._tab_builders = {}
        self._addon_initialised = False
        self.mapbuilder_dialog = None
        self.launch_options = None
        self.create_addon_dialog = None
        self.Delete_addon_Dialog = None

        if get_cs2_path() is None:
            msg_box = QMessageBox()
            msg_box.setIcon(QMessageBox.Warning)
            msg_box.setWindowTitle("Counter Strike 2 Not Found")
            msg_box.setText("Counter Strike 2 installation was not found automatically.\n\n"
                          "You can manually set the CS2 path in Settings > General > CS2 Path.\n\n"
                          "Would you like to continue anyway?")
            exit_button = msg_box.addButton("Exit", QMessageBox.RejectRole)
            settings_button = msg_box.addButton("Open Settings", QMessageBox.ActionRole)
            continue_button = msg_box.addButton("Continue Anyway", QMessageBox.AcceptRole)
            msg_box.setDefaultButton(settings_button)
            result = msg_box.exec()
            
            if msg_box.clickedButton() == exit_button:
                sys.exit(1)
            elif msg_box.clickedButton() == settings_button:
                QTimer.singleShot(500, self.open_preferences_dialog)

        self.tray = TrayIcon(self)
        self.quick_actions = QuickActions(self)
        self.addon_selector = AddonSelector(self)
        # Before setup_tabs: an editor built against an unresolved addon name used to
        # create a placeholder csgo_addons/addon folder on disk.
        self.addon_selector.resolve_saved_addon()
        self.setup_tabs()
        self.setup_buttons()
        if sys.platform == "win32":
            install_title_bar(self)
        install_modal_owner(QApplication.instance(), self)
        scroll_tabs_on_wheel(self.ui.MainWindowTools_tabs.tabBar())
        self.current_tab(False)

        self.setWindowTitle("Hammer 5 Tools")

        self.launchOptionPoller = QTimer(self)
        self.launchOptionPoller.setInterval(1000)
        self.launchOptionPoller.timeout.connect(self.addon_selector.update_launch_button_text)
        self.launchOptionPoller.start()

        QTimer.singleShot(100, self.deferred_update_check)
        self.window_state.restore()
        if get_settings_bool('APP', 'show_about_on_startup', True):
            QTimer.singleShot(500, self.open_about)
        
        QTimer.singleShot(2000, self.quick_actions.setup_file_associations)

        self.addon_watcher = QFileSystemWatcher(self)
        addons_dir = cs2_addons_dir("content")
        if addons_dir is not None and addons_dir.exists():
            self.addon_watcher.addPath(str(addons_dir))
            self.addon_watcher.directoryChanged.connect(self.addon_selector.refresh)

        set_docks_visible(self, True)
        validate_addon_structure()

    def trigger_update_check(self):
        # Manual check from Settings: surface the button and open the notes right away.
        check_updates("https://github.com/dertwist/Hammer5Tools", app_version, False,
                      on_update=lambda *args: self.on_update_available(*args, show=True))

    def deferred_update_check(self):
        try:
            # Startup check stays quiet: it only lights up the Update button.
            check_updates("https://github.com/dertwist/Hammer5Tools", app_version, True,
                          on_update=self.on_update_available)
        except Exception as e:
            log.error(f"Error checking updates: {e}")

    def on_update_available(self, update, releases, owner, repo, mgr, show=False):
        self._pending_update = (update, releases, owner, repo, mgr)
        version = getattr(getattr(update, 'TargetFullRelease', None), 'Version', None)
        self.update_button.setToolTip(f"Update to version {version}" if version else "An update is available")
        self.update_button.setVisible(True)
        if show:
            self.show_update_dialog()

    def show_update_dialog(self):
        if self._pending_update:
            show_update_notification(*self._pending_update)

    @exception_handler
    def update_title(self, status=None, file_path=None, text=None):
        # Feeds the persistent console line only; window title stays static.
        if file_path:
            if status == "saved":
                msg = f"Saved file [{file_path}]"
            elif status == "opened":
                msg = f"Opened file [{file_path}]"
            else:
                return
        elif text:
            msg = text
        else:
            return
        try: self.ui.console_label.setText(msg)
        except Exception: pass

    def _hook_undo_console(self, stack):
        """Report a QUndoStack's actions to the console line. A fresh push and a
        redo both advance the index by one, so count() disambiguates them."""
        if stack is None:
            return
        try:
            state = {"idx": stack.index(), "count": stack.count()}
        except (RuntimeError, AttributeError):
            return

        def on_index_changed(new_idx):
            try:
                prev_idx, prev_count = state["idx"], state["count"]
                count = stack.count()
                state["idx"], state["count"] = new_idx, count
                if count == 0:
                    return
                if count > prev_count:                       # new command pushed
                    txt = stack.text(new_idx - 1)
                    if txt: self.update_title(text=txt[:1].upper() + txt[1:])
                elif new_idx < prev_idx:                     # undo
                    txt = stack.text(new_idx)
                    if txt: self.update_title(text=f"Undo [{txt}]")
                elif new_idx > prev_idx:                     # redo
                    txt = stack.text(new_idx - 1)
                    if txt: self.update_title(text=f"Redo [{txt}]")
            except (RuntimeError, AttributeError):
                pass

        try:
            stack.indexChanged.connect(on_index_changed)
        except (RuntimeError, AttributeError):
            pass

    def current_tab(self, set_flag):
        if set_flag:
            try:
                set_settings_value('APP', 'current_tab', str(self.ui.MainWindowTools_tabs.currentIndex()))
            except Exception:
                pass
        else:
            try:
                current_tab = int(get_settings_value('APP', 'current_tab'))
                self.ui.MainWindowTools_tabs.setCurrentIndex(current_tab)
            except Exception:
                pass

    def open_file_in_batchcreator(self, file_path):
        # Same shape as the two below: switch first so the tab builds, then open.
        idx = self.ui.MainWindowTools_tabs.indexOf(self.ui.BatchCreator_tab)
        if idx >= 0:
            self.ui.MainWindowTools_tabs.setCurrentIndex(idx)
            self._ensure_tab()
        if not getattr(self, 'BatchCreator_MainWindow', None):
            print("AssetGroup Maker not initialized")
            return
        self.BatchCreator_MainWindow.open_filepath(file_path)

    def open_file_in_smartprop(self, file_path):
        if not file_path:
            return
        file_path = os.path.normpath(file_path)
        if "csgo_addons" in file_path.lower():
            parts = file_path.split(os.sep)
            for i, part in enumerate(parts):
                if part.lower() == "csgo_addons" and i + 1 < len(parts):
                    addon_hint = parts[i + 1]
                    if not self.quick_actions.confirm_addon_for(addon_hint):
                        return
                    break

        # Switch first: currentChanged fires synchronously and builds the editor.
        smartprop_tab_index = self.ui.MainWindowTools_tabs.indexOf(self.ui.smartpropeditor_tab)
        if smartprop_tab_index >= 0:
            self.ui.MainWindowTools_tabs.setCurrentIndex(smartprop_tab_index)
            self._ensure_tab()
        if not getattr(self, 'SmartPropEditorMainWindow', None):
            print("SmartProp Editor not initialized")
            return
        self.SmartPropEditorMainWindow.open_file(filename=file_path)

    def open_file_in_soundevent(self, file_path):
        if not file_path:
            return
        file_path = os.path.normpath(file_path)
        if "csgo_addons" in file_path.lower():
            parts = file_path.split(os.sep)
            for i, part in enumerate(parts):
                if part.lower() == "csgo_addons" and i + 1 < len(parts):
                    addon_hint = parts[i + 1]
                    if not self.quick_actions.confirm_addon_for(addon_hint):
                        return
                    break

        # Switch first: currentChanged fires synchronously and builds the editor.
        soundevent_tab_index = self.ui.MainWindowTools_tabs.indexOf(self.ui.soundeditor_tab)
        if soundevent_tab_index >= 0:
            self.ui.MainWindowTools_tabs.setCurrentIndex(soundevent_tab_index)
            self._ensure_tab()
        if not getattr(self, 'SoundEventEditorMainWindow', None):
            print("SoundEvent Editor not initialized")
            return
        self.SoundEventEditorMainWindow.load_soundevents(filepath=file_path)

    def open_file_in_vsnap(self, file_path):
        if not file_path:
            return
        if getattr(self, 'vsnapeditor_tab', None) is None:
            return
        tab_index = self.ui.MainWindowTools_tabs.indexOf(self.vsnapeditor_tab)
        if tab_index >= 0:
            self.ui.MainWindowTools_tabs.setCurrentIndex(tab_index)
            self._ensure_tab()
        if getattr(self, 'VSnapEditorMainWindow', None):
            self.VSnapEditorMainWindow.open_file(os.path.normpath(file_path))

    def setup_tabs(self):
        self.HotkeyEditorMainWindow_instance = HotkeyEditorMainWindow(parent=self)
        self.ui.hotkeyeditor_tab.layout().addWidget(self.HotkeyEditorMainWindow_instance)

        # Programmatically create DetailProp Editor tab
        from PySide6.QtWidgets import QWidget, QVBoxLayout
        from PySide6.QtGui import QIcon
        self.detailpropeditor_tab = QWidget()
        self.detailpropeditor_tab.setObjectName("detailpropeditor_tab")
        layout = QVBoxLayout(self.detailpropeditor_tab)
        layout.setContentsMargins(0, 0, 0, 0)

        insert_tab_after(
            self.ui.MainWindowTools_tabs, self.ui.hotkeyeditor_tab, self.detailpropeditor_tab,
            QIcon(":/valve_common/icons/tools/hammer/displacement_tool_icon.png"), "DetailProp Editor",
        )

        # VSnap editor: still in development, so it ships on the dev channel only.
        self.vsnapeditor_tab = None
        if not is_stable_release():
            self.vsnapeditor_tab = QWidget()
            self.vsnapeditor_tab.setObjectName("vsnapeditor_tab")
            vsnap_layout = QVBoxLayout(self.vsnapeditor_tab)
            vsnap_layout.setContentsMargins(0, 0, 0, 0)
            insert_tab_after(
                self.ui.MainWindowTools_tabs, self.detailpropeditor_tab, self.vsnapeditor_tab,
                QIcon(":/valve_common/icons/tools/modeldoc_editor/outliner_icon_vsnap_file.png"), "VSnap Editor",
            )

        # Hammer viewer: only when running from source, never in a frozen build (dev or stable channel).
        self.hammerviewer_tab = None
        if not getattr(sys, 'frozen', False):
            self.hammerviewer_tab = QWidget()
            self.hammerviewer_tab.setObjectName("hammerviewer_tab")
            hammer_layout = QVBoxLayout(self.hammerviewer_tab)
            hammer_layout.setContentsMargins(0, 0, 0, 0)
            insert_tab_after(
                self.ui.MainWindowTools_tabs, self.vsnapeditor_tab or self.detailpropeditor_tab, self.hammerviewer_tab,
                QIcon(":/icons/icons/hammer_icon.png"), "Hammer",
            )

        # Vmap reading experiments: disabled from dev and stable releases (experimental project).

        # Programmatically create Audio Editor tab (addon-independent, created once)
        from gui.editors.soundevent_editor.wave_editor import AudioEditor
        self.audio_editor_tab = QWidget()
        self.audio_editor_tab.setObjectName("audio_editor_tab")
        ae_layout = QVBoxLayout(self.audio_editor_tab)
        ae_layout.setContentsMargins(0, 0, 0, 0)
        self.AudioEditor_instance = AudioEditor(parent=self)
        ae_layout.addWidget(self.AudioEditor_instance)
        insert_tab_after(
            self.ui.MainWindowTools_tabs, self.ui.soundeditor_tab, self.audio_editor_tab,
            QIcon(":/valve_common/icons/tools/common/control_play.png"), "Audio Editor",
        )

        self.ui.MainWindowTools_tabs.currentChanged.connect(self._ensure_tab)

    def _ensure_tab(self, index=None):
        """Build the editor of the tab at `index` (the current one by default) if
        it hasn't been built yet. Popping the builder makes it run exactly once."""
        tabs = self.ui.MainWindowTools_tabs
        page = tabs.widget(tabs.currentIndex() if index is None else index)
        build = self._tab_builders.pop(page, None)
        if build is not None:
            build()

    def _build_batchcreator(self):
        self.BatchCreator_MainWindow = BatchCreatorMainWindow(update_title=self.update_title, parent=self)
        self.ui.BatchCreator_tab.layout().addWidget(self.BatchCreator_MainWindow)

    def _build_soundevent(self):
        self.SoundEventEditorMainWindow = SoundEventEditorMainWindow(update_title=self.update_title, parent=self)
        self.ui.soundeditor_tab.layout().addWidget(self.SoundEventEditorMainWindow)
        self._hook_undo_console(getattr(self.SoundEventEditorMainWindow, 'undo_stack', None))

    def _build_smartprop(self):
        self.SmartPropEditorMainWindow = SmartPropEditorMainWindow(update_title=self.update_title, parent=self)
        self.ui.smartpropeditor_tab.layout().addWidget(self.SmartPropEditorMainWindow)
        self._hook_undo_console(getattr(self.SmartPropEditorMainWindow, 'undo_stack', None))

    def _build_loading(self):
        self.LoadingEditorMainWindow = LoadingEditorMainWindow(parent=self)
        self.ui.Loading_Editor_Tab.layout().addWidget(self.LoadingEditorMainWindow)

    def _build_detailprop(self):
        from gui.forms.detail_prop_editor.main import DetailPropEditorWidget
        self.DetailPropEditorWidget_instance = DetailPropEditorWidget(parent=self)
        self.detailpropeditor_tab.layout().addWidget(self.DetailPropEditorWidget_instance)
        self._hook_undo_console(getattr(self.DetailPropEditorWidget_instance, 'undo_stack', None))

    def _build_vsnap(self):
        if getattr(self, 'VSnapEditorMainWindow', None) is not None:
            return
        if getattr(self, 'vsnapeditor_tab', None) is None:
            return
        from gui.editors.vsnap_editor.main import VSnapEditorMainWindow
        self.VSnapEditorMainWindow = VSnapEditorMainWindow(parent=self.vsnapeditor_tab)
        self.vsnapeditor_tab.layout().addWidget(self.VSnapEditorMainWindow)

    def _build_hammerviewer(self):
        if getattr(self, 'HammerViewerMainWindow', None) is not None:
            return
        if getattr(self, 'hammerviewer_tab', None) is None:
            return
        from gui.editors.hammer_viewer.main import HammerViewerMainWindow
        self.HammerViewerMainWindow = HammerViewerMainWindow(parent=self.hammerviewer_tab)
        self.hammerviewer_tab.layout().addWidget(self.HammerViewerMainWindow)

    def _build_vmapview(self):
        # Vmap reading experiments: experimental project, disabled in dev and stable releases.
        if getattr(self, 'vmapview_tab', None) is None:
            return
        from gui.editors.vmap_view.main import VmapViewMainWindow
        self.VmapViewMainWindow = VmapViewMainWindow(parent=self.vmapview_tab)
        self.vmapview_tab.layout().addWidget(self.VmapViewMainWindow)

    def setup_buttons(self):
        self.git_sync_button = SyncButton(self.centralWidget())
        _combo_idx = self.ui.horizontalLayout_2.indexOf(self.ui.ComboBoxSelectAddon)
        self.ui.horizontalLayout_2.insertWidget(_combo_idx + 1, self.git_sync_button)
        self.git = GitController(self, self.git_sync_button)
        self.ui.Launch_Addon_Button.clicked.connect(self.addon_selector.launch)
        self.ui.ComboBoxSelectAddon.wheelEvent = lambda event: None
        self.ui.ComboBoxSelectAddon.view().setAlternatingRowColors(True)
        self.ui.ComboBoxSelectAddon.currentTextChanged.connect(self.selected_addon_name)
        addon = get_addon_name()
        combo_items = [self.ui.ComboBoxSelectAddon.itemText(i) for i in range(self.ui.ComboBoxSelectAddon.count())]
        if addon not in combo_items: self.addon_selector.refresh()
        if self.ui.ComboBoxSelectAddon.currentText() == get_addon_name(): self.selected_addon_name()
        self.ui.ComboBoxSelectAddon.setCurrentText(get_addon_name())
        self.ui.ComboBoxSelectAddon.activated.connect(self.addon_selector.refresh)
        self.update_button = QPushButton("Update", self.centralWidget())
        self.update_button.setProperty("h5Component", "updateButton")
        self.update_button.setToolTip("An update is available")
        self.update_button.setVisible(False)
        self.update_button.clicked.connect(self.show_update_dialog)
        self.ui.horizontalLayout_2.insertWidget(
            self.ui.horizontalLayout_2.indexOf(self.ui.preferences_button) + 1, self.update_button)
        self.ui.preferences_button.clicked.connect(self.open_preferences_dialog)
        self.ui.my_twitter_button.clicked.connect(self.open_my_twitter)
        self.ui.discord.clicked.connect(self.open_discord)
        self.ui.documentation_button.clicked.connect(self.open_about)
        self.ui.mapbuilder.clicked.connect(self.open_mapbuilder_dialog)
        self._build_addon_actions_menu()
        self._build_utilities_menu()
        # Hide the dropdown arrow on menu tool buttons and ensure uniform height across the bottom bar.
        for b in (self.ui.utilities_button, self.ui.addon_actions_button):
            b.setProperty("h5Component", "mainMenuToolButton")
        self.ui.utilities_button.setMinimumWidth(0)

        h = 28
        for w in (
            self.ui.my_twitter_button,
            self.ui.discord,
            self.ui.documentation_button,
            self.ui.preferences_button,
            self.update_button,
            self.ui.utilities_button,
            self.ui.addon_actions_button,
            self.ui.ComboBoxSelectAddon,
            self.git_sync_button,
            self.ui.Launch_Addon_Button,
            self.ui.mapbuilder,
        ):
            w.setFixedHeight(h)
        for w in (self.ui.addon_actions_button, self.ui.mapbuilder):
            w.setFixedWidth(h)  # icon-only buttons stay square
        self.ui.console_label.setText("Ready")
        self.addon_selector.update_launch_button_text()

    def _build_addon_actions_menu(self):
        menu = AlternatingMenu(self)
        menu.addAction("Edit launch parameters", self.open_launch_options)
        menu.addSeparator()
        menu.addAction("Create new addon", self.open_create_addon_dialog)
        menu.addAction("Delete addon", self.delete_addon)
        menu.addSeparator()
        menu.addAction("Export addon", self.open_export_and_import_addon)
        menu.addAction("Import addon", self.import_addon_action)
        menu.addSeparator()
        menu.addAction("Open content folder", lambda: self.open_addons_folder("content"))
        menu.addAction("Open game folder", lambda: self.open_addons_folder("game"))
        self.ui.addon_actions_button.setMenu(menu)

    def utility_actions(self):
        """(label, callable) pairs shared by the Utilities button and the Tools menu."""
        return (
            ("SourcePorter", self._open_source_porter),
            ("UnrealPorter", self._open_unreal_porter),
            ("NavMesh Radar", self._open_navmesh_radar),
            ("Video To Texture", self._open_video_to_texture),
            ("Cleanup Content", lambda: CleanupDialog(self).show()),
            ("Cleanup _vrad3 cache", lambda: cleanup_vrad3_cache(self)),
        )

    def _build_utilities_menu(self):
        menu = AlternatingMenu(self)
        for label, slot in self.utility_actions():
            menu.addAction(label, slot)
        self.ui.utilities_button.setMenu(menu)

    def _open_source_porter(self):
        self.source_porter_dialog = SourcePorterWidget(parent=self)
        self.source_porter_dialog.show()

    def _open_unreal_porter(self):
        self.unreal_porter_dialog = UnrealPorterWidget(parent=self)
        self.unreal_porter_dialog.show()

    def _open_navmesh_radar(self):
        self.navmesh_radar_dialog = NavMeshRadarDialog(parent=self)
        self.navmesh_radar_dialog.show()

    def _open_video_to_texture(self):
        self.video_to_texture_dialog = VideoToTextureDialog(parent=self)
        self.video_to_texture_dialog.show()

    def closeEvent(self, event):
        # Capture geometry (including maximized/fullscreen state) while the
        # window is still visible, before it is hidden or destroyed.
        self.window_state.save()
        if get_settings_bool("APP", "minimize_to_tray", False):
            event.ignore()
            self.hide()
            set_docks_visible(self, False)
            self.show_minimize_message_once()
        else: self.exit_application()

    def _editor_slots(self):
        """Every editor this window hosts. Add a new editor here and nowhere else.

        Order is the order unsaved files are listed in and editors are torn down
        in. Slots without a build callable are constructed once in setup_tabs and
        survive an addon switch.
        """
        ui = self.ui
        return (
            EditorSlot('BatchCreator_MainWindow', "AssetGroup Maker",
                       ui.BatchCreator_tab, self._build_batchcreator),
            # SmartProp opens standalone for authoring and GUI testing even when
            # CS2 is unavailable: its explorer falls back to the working
            # directory and CS2-dependent operations stay guarded. So no
            # requires_cs2 here, unlike the editors below.
            EditorSlot('SmartPropEditorMainWindow', "SmartProp Editor",
                       ui.smartpropeditor_tab, self._build_smartprop),
            EditorSlot('SoundEventEditorMainWindow', "SoundEvent Editor",
                       ui.soundeditor_tab, self._build_soundevent, requires_cs2=True),
            EditorSlot('AudioEditor_instance', "Wave Editor",
                       getattr(self, 'audio_editor_tab', None)),
            EditorSlot('DetailPropEditorWidget_instance', "DetailProp Editor",
                       getattr(self, 'detailpropeditor_tab', None),
                       self._build_detailprop, requires_cs2=True),
            EditorSlot('LoadingEditorMainWindow', "Loading Editor",
                       ui.Loading_Editor_Tab, self._build_loading, requires_cs2=True),
            # Hidden in stable releases: the page is None then, so the slot is skipped everywhere.
            EditorSlot('VSnapEditorMainWindow', "VSnap Editor",
                       getattr(self, 'vsnapeditor_tab', None), self._build_vsnap),
            # Running from source only: the page is None in every frozen build, so the slot is skipped.
            EditorSlot('HammerViewerMainWindow', "Hammer Viewer",
                       getattr(self, 'hammerviewer_tab', None), self._build_hammerviewer, requires_cs2=True),
            # Vmap reading experiments: disabled in dev and stable releases (experimental project).
            # The slot's page is None when the tab is not created, so it is skipped everywhere.
            EditorSlot('VmapViewMainWindow', "Vmap View",
                       getattr(self, 'vmapview_tab', None), self._build_vmapview),
        )

    def collect_unsaved_files(self):
        """(editor_name, file_label, save_callable) for every unsaved file in the open editors."""
        return collect_unsaved(self, self._editor_slots())

    @exception_handler
    def selected_addon_name(self, text=None):
        new_addon = self.ui.ComboBoxSelectAddon.currentText()
        if not new_addon or new_addon in ADDON_PLACEHOLDERS: return
        current_addon = get_addon_name()
        if current_addon == new_addon and self._addon_initialised: return

        unsaved = self.collect_unsaved_files()
        if unsaved and current_addon and current_addon != new_addon:
            if UnsavedFilesDialog(unsaved, self).exec() != QDialog.Accepted:
                try:
                    self.ui.ComboBoxSelectAddon.currentTextChanged.disconnect(self.selected_addon_name)
                    self.ui.ComboBoxSelectAddon.setCurrentText(current_addon)
                finally:
                    self.ui.ComboBoxSelectAddon.currentTextChanged.connect(self.selected_addon_name)
                return

        set_addon_name(new_addon)
        slots = self._editor_slots()
        teardown(self, slots)
        self._tab_builders.clear()
        cs2_path = get_cs2_path()
        register_builders(slots, self._tab_builders, cs2_path is not None)
        if cs2_path is not None:
            if getattr(self, 'AudioEditor_instance', None):
                self.AudioEditor_instance.set_root(
                    str(addon_content_dir(new_addon) / 'sounds'))
        self._addon_initialised = True
        self._ensure_tab()

        if getattr(self, 'git', None):
            self.git.refresh()

    @exception_handler
    def open_addons_folder(self, folder_type="content"):
        cs2_path = get_cs2_path()
        if cs2_path is None:
            QMessageBox.warning(self, "CS2 Path Not Set", "CS2 installation path is not set. Please set it in Settings > General > CS2 Path."); return
        addon_name = self.ui.ComboBoxSelectAddon.currentText()
        folder_path = r"\game\csgo_addons" if folder_type == "game" else r"\content\csgo_addons"
        full_path = f"{cs2_path}{folder_path}\\{addon_name}"
        if os.path.exists(full_path): os.startfile(full_path)
        else: QMessageBox.warning(self, "Folder Not Found", f"The addon folder does not exist:\n{full_path}")

    @exception_handler
    def open_mapbuilder_dialog(self):
        if self.mapbuilder_dialog is None: self.mapbuilder_dialog = MapBuilderDialog(self)
        self.mapbuilder_dialog.show(); self.mapbuilder_dialog.raise_(); self.mapbuilder_dialog.activateWindow()

    @exception_handler
    def open_preferences_dialog(self):
        if self.preferences_dialog is None:
            self.preferences_dialog = PreferencesDialog(app_version, self); self.preferences_dialog.show()
            self.preferences_dialog.finished.connect(lambda: setattr(self, 'preferences_dialog', None))

    @exception_handler
    def open_launch_options(self):
        if self.launch_options is None:
            self.launch_options = LaunchOptionsDialog(); self.launch_options.show()
            self.launch_options.finished.connect(lambda: setattr(self, 'launch_options', None))

    def exit_application(self):
        self.current_tab(True)
        # Only overwrite the saved geometry when the window is actually visible;
        # exiting from the tray (window hidden) would otherwise clobber the
        # maximized state captured in closeEvent with a stale/normal geometry.
        if self.isVisible():
            self.window_state.save()
        if getattr(self, "tray", None) and getattr(self.tray, "icon", None):
            self.tray.icon.hide()
        QApplication.quit()


    def open_about(self):
        AboutDialog(app_version, self).exec()

    def open_create_addon_dialog(self):
        dialog = CreateAddonDialog(self)
        if dialog.exec() == QDialog.Accepted: self.addon_selector.refresh()

    def delete_addon(self):
        if delete_addon(self.ui):
            self.addon_selector.refresh()

    def open_export_and_import_addon(self):
        ExportAndImportAddonDialog(self).exec()

    def import_addon_action(self):
        dialog = ExportAndImportAddonDialog(self)
        dialog.do_import_addon()
        self.addon_selector.refresh()

    def open_my_twitter(self): webbrowser.open("https://twitter.com/dertwist")
    def open_discord(self): webbrowser.open("https://discord.gg/6X88yX8Y")

    # Qt virtual overrides: they keep Qt's camelCase and stay on the window.
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.window_state.schedule_save()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.window_state.schedule_save()

    def changeEvent(self, event):
        super().changeEvent(event)
        # Persist maximize/restore/fullscreen transitions promptly.
        if event.type() == QEvent.WindowStateChange:
            self.window_state.save()

    def show_minimize_message_once(self): pass

def handle_new_connection(server, widget):
    socket = server.nextPendingConnection()
    if socket.waitForReadyRead(1000):
        data = socket.readAll().data()
        message = IPCMessage.parse(data)
        if message:
            arguments = message.get("arguments") or []
            if "--console" in arguments:
                from gui.other.console import open_console
                open_console()
            command = message.get("command")
            if command == IPCCommand.SHOW_WINDOW.value:
                widget.tray.restore_window()
            elif command == IPCCommand.OPEN_FILE.value:
                file_path = message.get("file_path")
                editor_type = message.get("editor_type")
                if file_path:
                    widget.tray.restore_window()
                    ext = os.path.splitext(file_path)[1].lower()
                    if editor_type == "soundevent" or ext == '.vsndevts':
                        widget.open_file_in_soundevent(file_path)
                    elif editor_type == "vsnap" or ext == '.vsnap':
                        widget.open_file_in_vsnap(file_path)
                    else:
                        widget.open_file_in_smartprop(file_path)
            elif command == IPCCommand.CREATE_VMDL.value:
                widget.tray.restore_window()
                widget.quick_actions.open_quick_create_dialog(message.get("file_path"), "vmdl")
            elif command == IPCCommand.QUICK_VMDL.value:
                widget.tray.restore_window()
                widget.quick_actions.create_vmdl(message.get("file_path"))
            elif command == IPCCommand.QUICK_BATCH.value:
                widget.tray.restore_window()
                widget.quick_actions.create_compile_batch(message.get("file_path"))
            elif command == IPCCommand.QUICK_PROCESS.value:
                widget.tray.restore_window()
                widget.quick_actions.compile_folder(message.get("file_path"))
            elif command == IPCCommand.QUICK_PROCESS_FILE.value:
                widget.tray.restore_window()
                widget.quick_actions.compile_file(message.get("file_path"))
    socket.disconnectFromServer()

def start_instance_server(widget):
    from gui.shell.ipc_server_utils import set_ipc_server
    server = QLocalServer()
    set_ipc_server(server)
    if not server.listen(INSTANCE_KEY):
        # On POSIX/macOS, a stale socket file from an unclean exit can prevent listen.
        QLocalServer.removeServer(INSTANCE_KEY)
        if not server.listen(INSTANCE_KEY):
            raise RuntimeError(f"Could not start the instance IPC server: {server.errorString()}")
    server.newConnection.connect(lambda: handle_new_connection(server, widget))
    return server

"""Hammer viewer: a read-only, Hammer-like view of a source ``.vmap``.

Development builds only (see ``app_core.setup_tabs``). The map is read and flattened on
a worker thread; the 3D view then uploads it a little per frame. Clicking an object in
the view selects its outliner row and the other way round. Visibility Groups (Hammer's
auto vis groups) and Selection Sets hide what they hold; clicking a set selects it.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDockWidget,
    QFileDialog,
    QHeaderView,
    QLabel,
    QMainWindow,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QTreeWidgetItemIterator,
    QCheckBox,
)

from core.bridge.map_viewer import addon_of_map, prepare_map_scene, release_map_scene
from gui.editors.hammer_viewer.viewport import HammerViewport
from gui.settings.common import addon_content_dir, get_addon_name, get_cs2_path

log = logging.getLogger(__name__)

_ID_ROLE = Qt.UserRole
_NODE_ROLE = Qt.UserRole + 1
_GROUP_ROLE = Qt.UserRole + 2


class _PrepareWorker(QThread):
    """Reads and flattens a map off the GUI thread."""

    prepared = Signal(object)
    failed = Signal(str)

    def __init__(self, path: str, parent=None) -> None:
        super().__init__(parent)
        self._path = path

    def run(self) -> None:
        try:
            self.prepared.emit(prepare_map_scene(self._path))
        except Exception as error:
            log.exception("Could not read %s", self._path)
            self.failed.emit(str(error))


class HammerViewerMainWindow(QMainWindow):
    """The Hammer viewer tab."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.Widget)
        self._worker: _PrepareWorker | None = None
        self._items: dict[str, QTreeWidgetItem] = {}
        self._syncing = False
        self._path: str | None = None
        # The hidden objects, as the map's visibility manager saved them; sets and groups only show and edit them.
        self._hidden: set[str] = set()

        cs2 = get_cs2_path()
        self._addon = get_addon_name() or ""
        self.viewport = HammerViewport(os.path.join(cs2, "game") if cs2 else "", self._addon, self)
        self.setCentralWidget(self.viewport)
        self.viewport.picked.connect(self._on_picked)
        self.viewport.progress.connect(self._on_progress)
        self.viewport.failed.connect(self._on_failed)
        self.viewport.frame_time.connect(self._on_frame_time)

        self._build_toolbar()
        self._build_docks()
        self._status = QLabel("Open a .vmap to view it.")
        self._timing = QLabel()
        self.statusBar().addWidget(self._status, 1)
        self.statusBar().addPermanentWidget(self._timing)

    # -- layout ----------------------------------------------------------------

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("View", self)
        toolbar.setMovable(False)
        self.addToolBar(toolbar)
        open_button = QPushButton("Open map…")
        open_button.clicked.connect(self.open_dialog)
        toolbar.addWidget(open_button)
        toolbar.addSeparator()
        self._shading = QComboBox()
        self._shading.addItem("Lit", "lit")
        self._shading.addItem("Unlit", "unlit")
        self._shading.addItem("Wireframe", "wireframe")
        self._shading.currentIndexChanged.connect(self._on_shading)
        toolbar.addWidget(self._shading)
        grid = QCheckBox("Grid")
        grid.setChecked(True)
        grid.toggled.connect(self._on_grid)
        toolbar.addWidget(grid)
        tools = QCheckBox("Tool materials")
        tools.setToolTip("Show meshes with tool materials (clip, trigger, nodraw); they draw opaque")
        tools.toggled.connect(self._on_tools)
        toolbar.addWidget(tools)
        frame = QPushButton("Frame selection")
        frame.setToolTip("Frame the selected objects (F); with nothing selected, the whole map")
        frame.clicked.connect(self.frame_selection)
        toolbar.addWidget(frame)
        unhide = QPushButton("Unhide all")
        unhide.setToolTip("Show the objects the map was saved with hidden (U)")
        unhide.clicked.connect(self.unhide_all)
        toolbar.addWidget(unhide)

    def _build_docks(self) -> None:
        self.outliner = QTreeWidget()
        self.outliner.setHeaderHidden(True)
        self.outliner.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.outliner.itemSelectionChanged.connect(self._on_outliner_selection)
        self.outliner.itemDoubleClicked.connect(lambda *_: self.frame_selection())
        outliner_dock = QDockWidget("Outliner", self)
        outliner_dock.setObjectName("hammer_viewer_outliner")
        outliner_dock.setWidget(self.outliner)
        self.addDockWidget(Qt.RightDockWidgetArea, outliner_dock)

        self.visibility_groups = QTreeWidget()
        self.visibility_groups.setHeaderLabels(["Group", "Num"])
        self.visibility_groups.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.visibility_groups.header().setStretchLastSection(False)
        self.visibility_groups.itemChanged.connect(self._on_group_toggled)
        groups_dock = QDockWidget("Visibility Groups", self)
        groups_dock.setObjectName("hammer_viewer_visibility_groups")
        groups_dock.setWidget(self.visibility_groups)
        self.addDockWidget(Qt.RightDockWidgetArea, groups_dock)

        self.selection_sets = QTreeWidget()
        self.selection_sets.setHeaderLabels(["Vis", "Selection", "Num"])
        self.selection_sets.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.selection_sets.header().setStretchLastSection(False)
        self.selection_sets.itemChanged.connect(self._on_group_toggled)
        self.selection_sets.itemClicked.connect(self._on_selection_set_clicked)
        sets_dock = QDockWidget("Selection Sets", self)
        sets_dock.setObjectName("hammer_viewer_selection_sets")
        sets_dock.setWidget(self.selection_sets)
        self.addDockWidget(Qt.RightDockWidgetArea, sets_dock)
        self.splitDockWidget(groups_dock, outliner_dock, Qt.Vertical)
        self.splitDockWidget(groups_dock, sets_dock, Qt.Vertical)

        self.properties = QTableWidget(0, 2)
        self.properties.setHorizontalHeaderLabels(["Key", "Value"])
        self.properties.verticalHeader().setVisible(False)
        self.properties.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.properties.horizontalHeader().setStretchLastSection(True)
        self.properties.setEditTriggers(QTableWidget.NoEditTriggers)
        properties_dock = QDockWidget("Object Properties", self)
        properties_dock.setObjectName("hammer_viewer_properties")
        properties_dock.setWidget(self.properties)
        self.addDockWidget(Qt.RightDockWidgetArea, properties_dock)

    # -- loading ---------------------------------------------------------------

    def open_dialog(self) -> None:
        start = addon_content_dir(self._addon)
        start_dir = str(start / "maps") if start and (start / "maps").is_dir() else str(start or "")
        path, _ = QFileDialog.getOpenFileName(self, "Open map", start_dir, "Hammer map (*.vmap)")
        if path:
            self.open_file(path)

    def open_file(self, path: str) -> None:
        """Reads ``path`` in the background, then shows it."""
        if self._worker is not None and self._worker.isRunning():
            self._status.setText("Still reading the previous map…")
            return
        self._path = path
        self._status.setText(f"Reading {Path(path).name}…")
        self._worker = _PrepareWorker(path, self)
        self._worker.prepared.connect(self._on_prepared)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_prepared(self, scene) -> None:
        if self.viewport is None:
            release_map_scene(scene)
            return
        # The map's own addon holds its compiled materials, sky and models, whatever addon the app has selected.
        self.viewport.set_addon(addon_of_map(self._path) or self._addon)
        self._fill_outliner(scene.outline)
        self._fill_groups(scene)
        self.viewport.show_scene(scene)
        self._bounds = scene.bounds
        for message in scene.diagnostics:
            log.warning("%s: %s", self._path, message)
        warnings = f", {len(scene.diagnostics)} warnings (see log)" if scene.diagnostics else ""
        self._status.setText(
            f"{Path(self._path).name}: {scene.meshes} mesh parts, {scene.entities} entities, "
            f"{scene.models} SmartProp models, {scene.markers} markers{warnings}. Uploading…"
        )
        self._summary = self._status.text().removesuffix(" Uploading…")

    def _on_progress(self, loaded: int, total: int) -> None:
        if loaded >= total:
            self._status.setText(self._summary)
        else:
            self._status.setText(f"{self._summary} Uploading {loaded}/{total}…")

    def _on_failed(self, message: str) -> None:
        self._status.setText(f"Error: {message.splitlines()[0] if message else 'unknown'}")

    def _on_frame_time(self, milliseconds: float) -> None:
        self._timing.setText(f"{milliseconds:.1f} ms")

    # -- outliner and selection -----------------------------------------------

    def _fill_outliner(self, root: dict) -> None:
        self._syncing = True
        try:
            self.outliner.clear()
            self._items.clear()
            for child in root.get("children", []):
                self.outliner.addTopLevelItem(self._make_item(child))
        finally:
            self._syncing = False
        self.properties.setRowCount(0)

    def _make_item(self, node: dict) -> QTreeWidgetItem:
        item = QTreeWidgetItem([node["label"]])
        item.setData(0, _ID_ROLE, node["id"])
        item.setData(0, _NODE_ROLE, node)
        item.setToolTip(0, node["class"])
        if node.get("hidden"):
            item.setForeground(0, self.palette().placeholderText())
        self._items[node["id"]] = item
        for child in node.get("children", []):
            item.addChild(self._make_item(child))
        return item

    def _on_picked(self, owner) -> None:
        self._syncing = True
        try:
            self.outliner.clearSelection()
            item = self._items.get(owner) if owner else None
            if item is not None:
                item.setSelected(True)
                self.outliner.scrollToItem(item)
        finally:
            self._syncing = False
        self._on_outliner_selection()

    def _on_outliner_selection(self) -> None:
        if self._syncing:
            return
        selected = self.outliner.selectedItems()
        ids = []
        for item in selected:
            # Selecting a group selects what it contains, as in Hammer.
            iterator = QTreeWidgetItemIterator(item)
            while iterator.value() is not None and (iterator.value() is item or _is_descendant(iterator.value(), item)):
                ids.append(iterator.value().data(0, _ID_ROLE))
                iterator += 1
        self.viewport.set_selection(ids)
        self._show_properties(selected[0].data(0, _NODE_ROLE) if len(selected) == 1 else None)

    def _show_properties(self, node: dict | None) -> None:
        rows = []
        if node is not None:
            rows.append(("class", node["class"]))
            if "origin" in node:
                rows.append(("origin", " ".join(f"{value:g}" for value in node["origin"])))
            rows.extend(sorted(node.get("properties", {}).items()))
        self.properties.setRowCount(len(rows))
        for row, (key, value) in enumerate(rows):
            self.properties.setItem(row, 0, QTableWidgetItem(key))
            self.properties.setItem(row, 1, QTableWidgetItem(str(value)))

    # -- visibility groups and selection sets ---------------------------------

    def _fill_groups(self, scene) -> None:
        self._hidden = set(scene.hidden)
        for tree, groups in ((self.visibility_groups, scene.visibility_groups),
                             (self.selection_sets, scene.selection_sets)):
            tree.blockSignals(True)
            try:
                tree.clear()
                for group in groups:
                    tree.addTopLevelItem(self._make_group_item(group, sets=tree is self.selection_sets))
                tree.expandAll()
            finally:
                tree.blockSignals(False)
        self._apply_hidden()

    def _make_group_item(self, group, *, sets: bool) -> QTreeWidgetItem:
        columns = ["", group.name or "(unnamed)", str(group.count)] if sets else [group.name, str(group.count)]
        item = QTreeWidgetItem(columns)
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        item.setData(0, _GROUP_ROLE, group.ids)
        item.setCheckState(0, self._check_state(group.ids))
        for child in group.children:
            item.addChild(self._make_group_item(child, sets=sets))
        return item

    def _check_state(self, ids) -> Qt.CheckState:
        """Shown, hidden or partly hidden, from the map's hidden objects, as Hammer's Vis column shows a set."""
        hidden = sum(1 for node_id in ids if node_id in self._hidden)
        if hidden == 0:
            return Qt.Checked
        return Qt.Unchecked if hidden == len(ids) else Qt.PartiallyChecked

    def _on_group_toggled(self, item: QTreeWidgetItem, column: int) -> None:
        if column != 0:
            return
        ids = item.data(0, _GROUP_ROLE) or []
        if item.checkState(0) == Qt.Unchecked:
            self._hidden.update(ids)
        else:
            self._hidden.difference_update(ids)
        self._apply_hidden()

    def _apply_hidden(self) -> None:
        """Hides the hidden objects and refreshes every group's and set's check from them."""
        for tree in (self.visibility_groups, self.selection_sets):
            tree.blockSignals(True)
            try:
                iterator = QTreeWidgetItemIterator(tree)
                while iterator.value() is not None:
                    item = iterator.value()
                    item.setCheckState(0, self._check_state(item.data(0, _GROUP_ROLE) or []))
                    iterator += 1
            finally:
                tree.blockSignals(False)
        self.viewport.set_hidden(sorted(self._hidden))

    def _on_selection_set_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        if column == 0:
            return  # the eye column toggles visibility only
        self.select_ids(item.data(0, _GROUP_ROLE) or [])

    def select_ids(self, ids) -> None:
        """Selects the outliner rows of ``ids`` and outlines them in the view."""
        self._syncing = True
        try:
            self.outliner.clearSelection()
            first = None
            for node_id in ids:
                item = self._items.get(node_id)
                if item is not None:
                    item.setSelected(True)
                    first = first or item
            if first is not None:
                self.outliner.scrollToItem(first)
        finally:
            self._syncing = False
        self._on_outliner_selection()

    def unhide_all(self) -> None:
        self._hidden.clear()
        self._apply_hidden()

    def frame_selection(self) -> None:
        points = []
        for item in self.outliner.selectedItems():
            node = item.data(0, _NODE_ROLE)
            if node and "origin" in node:
                points.append(node["origin"])
        if points:
            minimum = [min(point[axis] for point in points) - 128 for axis in range(3)]
            maximum = [max(point[axis] for point in points) + 128 for axis in range(3)]
            self.viewport.frame_box(minimum, maximum)
        elif getattr(self, "_bounds", None):
            self.viewport.frame_box(*self._bounds)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_F and not event.modifiers():
            self.frame_selection()
        elif event.key() == Qt.Key_U and not event.modifiers():
            self.unhide_all()
        elif event.key() == Qt.Key_Escape:
            self.outliner.clearSelection()
        else:
            super().keyPressEvent(event)

    # -- options -------------------------------------------------------------

    def _on_shading(self) -> None:
        self.viewport.shading = self._shading.currentData()
        self.viewport.update()

    def _on_grid(self, checked: bool) -> None:
        self.viewport.show_grid = checked
        self.viewport.update()

    def _on_tools(self, checked: bool) -> None:
        self.viewport.show_tools = checked
        self.viewport.update()

    def closeEvent(self, event) -> None:
        if self._worker is not None:
            self._worker.wait()
        self.viewport.close_viewer()
        super().closeEvent(event)


def _is_descendant(item: QTreeWidgetItem, ancestor: QTreeWidgetItem) -> bool:
    parent = item.parent()
    while parent is not None:
        if parent is ancestor:
            return True
        parent = parent.parent()
    return False

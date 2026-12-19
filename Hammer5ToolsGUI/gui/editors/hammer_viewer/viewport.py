"""The 3D view of the Hammer viewer: VRF's renderer drawing into a QOpenGLWidget.

The native viewer needs an OpenGL 4.6 core context, which this widget asks Qt for.
Navigation is the SmartProp editor's, with its camera and fly helpers: hold the right
button to look and fly with WASD, E/Space up, Q/C down (Shift faster, Ctrl/Alt slower,
the wheel sets the fly speed); the middle button orbits, Shift+middle pans, Ctrl+middle
zooms, the wheel zooms; a left click picks.
"""

from __future__ import annotations

import logging
import time

import numpy as np
from PySide6.QtCore import QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from core.bridge.map_viewer import MapViewer
from gui.editors.smartprop_editor.viewport_3d.camera import Camera
from gui.editors.smartprop_editor.viewport_3d.render_area import (
    fly_lock_cursor,
    fly_look_delta,
    fly_step,
    fly_unlock_cursor,
)

log = logging.getLogger(__name__)


def viewer_surface_format() -> QSurfaceFormat:
    """The context the native viewer needs."""
    surface = QSurfaceFormat()
    surface.setVersion(4, 6)
    surface.setProfile(QSurfaceFormat.CoreProfile)
    surface.setDepthBufferSize(24)
    surface.setStencilBufferSize(8)
    return surface


def frame_source_box(camera: Camera, minimum, maximum) -> None:
    """Fits the SmartProp camera (GL, Y up) to a box in map (Source, Z up) space."""
    corners = np.array([[x, z, -y] for x in (minimum[0], maximum[0]) for y in (minimum[1], maximum[1])
                        for z in (minimum[2], maximum[2])], dtype=np.float32)
    camera.fit_to_bounds(corners.min(axis=0), corners.max(axis=0))


def source_eye_target(camera: Camera) -> tuple[list[float], list[float]]:
    """The camera's eye and target in map (Source, Z up) space, for the renderer."""
    def to_source(point):
        return [float(point[0]), float(-point[2]), float(point[1])]

    return to_source(camera.position), to_source(camera.target)


class HammerViewport(QOpenGLWidget):
    """Draws a prepared map and reports picks as node ids (``None`` for empty space)."""

    picked = Signal(object)
    progress = Signal(int, int)
    failed = Signal(str)
    frame_time = Signal(float)

    def __init__(self, game_directory: str, addon: str, parent=None) -> None:
        super().__init__(parent)
        self.setFormat(viewer_surface_format())
        self.setFocusPolicy(Qt.StrongFocus)
        self.camera = Camera()
        self.fly_speed = 500.0
        self.shading = "lit"
        self.show_grid = True
        self.show_tools = False
        self.grid_step = 16.0
        self._game_directory = game_directory
        self._addon = addon
        self._viewer: MapViewer | None = None
        self._pending_scene = None
        self._pending_selection: list[str] | None = None
        self._pending_hidden: list[str] | None = None
        self._pick: tuple[int, int] | None = None
        self._loading = False
        self._create_pending = False
        self._pressed_keys: set[int] = set()
        self._is_flying = False
        self._action: str | None = None
        self._last_mouse_pos = QPointF()
        self._last_tick = time.perf_counter()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    # -- scene ---------------------------------------------------------------

    def show_scene(self, scene) -> None:
        """Takes over a prepared scene and starts uploading it."""
        if scene.bounds[0] != scene.bounds[1]:
            frame_source_box(self.camera, *scene.bounds)
        self._pending_scene = scene
        self._loading = True
        self._wake()

    def set_selection(self, ids) -> None:
        self._pending_selection = [str(value) for value in ids]
        self.update()

    def set_addon(self, addon: str) -> None:
        """Mounts ``addon``'s compiled files for the next scene, recreating the native viewer when it changes."""
        if addon == self._addon:
            return
        self.close_viewer()
        self._addon = addon
        self._create_pending = True
        self._wake()

    def set_hidden(self, ids) -> None:
        self._pending_hidden = [str(value) for value in ids]
        self.update()

    def frame_box(self, minimum, maximum) -> None:
        frame_source_box(self.camera, minimum, maximum)
        self.update()

    # -- GL ------------------------------------------------------------------

    def initializeGL(self) -> None:
        self._create_viewer()

    def _create_viewer(self) -> None:
        self._create_pending = False
        context = self.context().format()
        if (context.majorVersion(), context.minorVersion()) < (4, 6):
            self.failed.emit(
                f"The viewer needs OpenGL 4.6; the driver gave {context.majorVersion()}.{context.minorVersion()}."
            )
            return
        try:
            self._viewer = MapViewer(self._game_directory, self._addon)
        except Exception as error:  # the native core reports missing exports and GL failures alike
            log.exception("Map viewer could not start")
            self.failed.emit(str(error))

    def paintGL(self) -> None:
        if self._create_pending:
            self._create_viewer()
        if self._viewer is None:
            return
        try:
            if self._pending_scene is not None:
                self._viewer.show(self._pending_scene)
                self._pending_scene = None
            if self._pending_hidden is not None:
                self._viewer.hide(self._pending_hidden)
                self._pending_hidden = None
            if self._pending_selection is not None:
                self._viewer.select(self._pending_selection)
                self._pending_selection = None
            ratio = self.devicePixelRatioF()
            started = time.perf_counter()
            self.camera.aspect = self.width() / max(1, self.height())
            eye, target = source_eye_target(self.camera)
            frame = self._viewer.render(
                self.defaultFramebufferObject(),
                round(self.width() * ratio),
                round(self.height() * ratio),
                eye,
                target,
                shading=self.shading,
                grid=self.show_grid,
                grid_step=self.grid_step,
                tools=self.show_tools,
                pick=self._pick,
            )
            self.frame_time.emit((time.perf_counter() - started) * 1000.0)
        except Exception as error:
            log.exception("Map viewer frame failed")
            self._viewer = None
            self._timer.stop()
            self.failed.emit(str(error))
            return
        self._pick = None
        for message in frame.messages:
            log.warning("Renderer: %s", message)
        for owner in frame.picks:
            self.picked.emit(owner)
        if self._loading:
            self.progress.emit(frame.loaded, frame.total)
            self._loading = frame.loaded < frame.total

    def close_viewer(self) -> None:
        """Releases the native viewer with its context current."""
        self._timer.stop()
        if self._viewer is None:
            return
        self.makeCurrent()
        try:
            self._viewer.close()
        finally:
            self._viewer = None
            self.doneCurrent()

    # -- input ---------------------------------------------------------------

    def _wake(self) -> None:
        if not self._timer.isActive() and self.isVisible():
            self._last_tick = time.perf_counter()
            self._timer.start()

    def showEvent(self, event) -> None:
        # VRF streams texture mips in over the frames it draws, so the view redraws continuously while shown.
        super().showEvent(event)
        self._wake()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self) -> None:
        now = time.perf_counter()
        elapsed, self._last_tick = max(0.001, min(now - self._last_tick, 0.1)), now
        if self._is_flying:
            fly_step(self.camera, self._pressed_keys, self.fly_speed, elapsed)
        self.update()

    def _stop_flying(self) -> None:
        if self._is_flying:
            self._is_flying = False
            self._pressed_keys.clear()
            fly_unlock_cursor(self)

    def mousePressEvent(self, event) -> None:
        self.setFocus()
        self._last_mouse_pos = event.position()
        if event.button() == Qt.RightButton:
            self._is_flying = True
            self._pressed_keys.clear()
            fly_lock_cursor(self)
            self._wake()
        elif event.button() == Qt.LeftButton:
            ratio = self.devicePixelRatioF()
            position = event.position()
            self._pick = (round(position.x() * ratio), round(position.y() * ratio))
            self._wake()
        elif event.button() == Qt.MiddleButton:
            if event.modifiers() & Qt.ControlModifier:
                self._action = "zoom"
            elif event.modifiers() & Qt.ShiftModifier:
                self._action = "pan"
            else:
                self._action = "orbit"

    def mouseMoveEvent(self, event) -> None:
        if self._is_flying:
            self.camera.look(*fly_look_delta(self, event))
            self.update()
            return
        position = event.position()
        dx = position.x() - self._last_mouse_pos.x()
        dy = position.y() - self._last_mouse_pos.y()
        if self._action == "orbit":
            self.camera.orbit(dx, dy)
        elif self._action == "pan":
            self.camera.pan(dx, dy)
        elif self._action == "zoom":
            self.camera.zoom(-(dx - dy))
        self._last_mouse_pos = position
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.RightButton and self._is_flying:
            self._stop_flying()
            return
        self._action = None

    def wheelEvent(self, event) -> None:
        if self._is_flying:
            factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
            self.fly_speed = max(10.0, min(20000.0, self.fly_speed * factor))
            return
        self.camera.zoom(event.angleDelta().y())
        self.update()

    def keyPressEvent(self, event) -> None:
        if self._is_flying:
            if not event.isAutoRepeat():
                self._pressed_keys.add(event.key())
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if self._is_flying:
            if not event.isAutoRepeat():
                self._pressed_keys.discard(event.key())
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        self._stop_flying()
        self._action = None
        super().focusOutEvent(event)

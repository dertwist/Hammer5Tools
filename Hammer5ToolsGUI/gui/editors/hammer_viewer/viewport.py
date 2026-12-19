"""The 3D view of the Hammer viewer: VRF's renderer drawing into a QOpenGLWidget.

The native viewer needs an OpenGL 4.6 core context, which this widget asks Qt for.
The camera lives here, in map (Source, Z-up) space: hold the right mouse button (or
toggle with Z) to look around and fly with WASD/QE, Shift to go faster; the middle
button pans and the wheel moves forward. A left click picks.
"""

from __future__ import annotations

import logging
import math
import time

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from core.bridge.map_viewer import MapViewer

log = logging.getLogger(__name__)

_FLY_KEYS = {
    Qt.Key_W: (1, 0, 0), Qt.Key_S: (-1, 0, 0),
    Qt.Key_D: (0, 1, 0), Qt.Key_A: (0, -1, 0),
    Qt.Key_E: (0, 0, 1), Qt.Key_Q: (0, 0, -1),
}


def viewer_surface_format() -> QSurfaceFormat:
    """The context the native viewer needs."""
    surface = QSurfaceFormat()
    surface.setVersion(4, 6)
    surface.setProfile(QSurfaceFormat.CoreProfile)
    surface.setDepthBufferSize(24)
    surface.setStencilBufferSize(8)
    return surface


class FlyCamera:
    """A Hammer-style perspective camera: a position and yaw/pitch in degrees, Z up."""

    def __init__(self) -> None:
        self.position = [0.0, -512.0, 256.0]
        self.yaw = 90.0
        self.pitch = -20.0

    def forward(self) -> tuple[float, float, float]:
        yaw, pitch = math.radians(self.yaw), math.radians(self.pitch)
        return (math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), math.sin(pitch))

    def right(self) -> tuple[float, float, float]:
        yaw = math.radians(self.yaw)
        return (math.sin(yaw), -math.cos(yaw), 0.0)

    def target(self) -> list[float]:
        return [p + f for p, f in zip(self.position, self.forward())]

    def move(self, forward: float, right: float, up: float) -> None:
        f, r = self.forward(), self.right()
        for axis in range(3):
            self.position[axis] += f[axis] * forward + r[axis] * right + (up if axis == 2 else 0.0)

    def look(self, dx: float, dy: float) -> None:
        self.yaw = (self.yaw - dx * 0.2) % 360.0
        self.pitch = max(-89.0, min(89.0, self.pitch - dy * 0.2))

    def frame(self, minimum, maximum) -> None:
        """Looks at the box from the south-west, far enough to see all of it."""
        center = [(a + b) / 2 for a, b in zip(minimum, maximum)]
        radius = max(32.0, math.dist(minimum, maximum) / 2)
        self.yaw, self.pitch = 45.0, -30.0
        f = self.forward()
        distance = radius / math.tan(math.radians(37.5))
        self.position = [c - fa * distance for c, fa in zip(center, f)]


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
        self.setMouseTracking(False)
        self.camera = FlyCamera()
        self.shading = "lit"
        self.show_grid = True
        self.show_tools = False
        self.grid_step = 16.0
        self._game_directory = game_directory
        self._addon = addon
        self._viewer: MapViewer | None = None
        self._pending_scene = None
        self._pending_selection: list[str] | None = None
        self._pick: tuple[int, int] | None = None
        self._loading = False
        self._keys: set[int] = set()
        self._looking = False
        self._look_toggled = False
        self._last_mouse: QPoint | None = None
        self._press_position: QPoint | None = None
        self._panning = False
        self._last_tick = time.perf_counter()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    # -- scene ---------------------------------------------------------------

    def show_scene(self, scene) -> None:
        """Takes over a prepared scene and starts uploading it."""
        if scene.bounds[0] != scene.bounds[1]:
            self.camera.frame(*scene.bounds)
        self._pending_scene = scene
        self._loading = True
        self._wake()

    def set_selection(self, ids) -> None:
        self._pending_selection = [str(value) for value in ids]
        self.update()

    def frame_box(self, minimum, maximum) -> None:
        self.camera.frame(minimum, maximum)
        self.update()

    # -- GL ------------------------------------------------------------------

    def initializeGL(self) -> None:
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
        if self._viewer is None:
            return
        try:
            if self._pending_scene is not None:
                self._viewer.show(self._pending_scene)
                self._pending_scene = None
            if self._pending_selection is not None:
                self._viewer.select(self._pending_selection)
                self._pending_selection = None
            ratio = self.devicePixelRatioF()
            started = time.perf_counter()
            frame = self._viewer.render(
                self.defaultFramebufferObject(),
                round(self.width() * ratio),
                round(self.height() * ratio),
                self.camera.position,
                self.camera.target(),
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
        elapsed, self._last_tick = min(now - self._last_tick, 0.1), now
        if self._looking:
            speed = 1600.0 if Qt.Key_Shift in self._keys else 400.0
            forward = right = up = 0.0
            for key in self._keys:
                if key in _FLY_KEYS:
                    f, r, u = _FLY_KEYS[key]
                    forward, right, up = forward + f, right + r, up + u
            if forward or right or up:
                self.camera.move(forward * speed * elapsed, right * speed * elapsed, up * speed * elapsed)
        self.update()

    def _set_looking(self, looking: bool) -> None:
        if looking == self._looking:
            return
        self._looking = looking
        if looking:
            self.setCursor(Qt.BlankCursor)
            self._last_mouse = QCursor.pos()
            self.setMouseTracking(True)
            self._wake()
        else:
            self.unsetCursor()
            self.setMouseTracking(False)

    def mousePressEvent(self, event) -> None:
        self.setFocus()
        if event.button() == Qt.RightButton:
            self._set_looking(True)
        elif event.button() == Qt.MiddleButton:
            self._panning = True
            self._last_mouse = QCursor.pos()
        elif event.button() == Qt.LeftButton and not self._looking:
            self._press_position = event.position().toPoint()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.RightButton and not self._look_toggled:
            self._set_looking(False)
        elif event.button() == Qt.MiddleButton:
            self._panning = False
        elif event.button() == Qt.LeftButton and self._press_position is not None:
            position = event.position().toPoint()
            if (position - self._press_position).manhattanLength() < 4:
                ratio = self.devicePixelRatioF()
                self._pick = (round(position.x() * ratio), round(position.y() * ratio))
                self._wake()
            self._press_position = None

    def mouseMoveEvent(self, event) -> None:
        if not (self._looking or self._panning) or self._last_mouse is None:
            return
        current = QCursor.pos()
        delta = current - self._last_mouse
        if self._looking:
            self.camera.look(delta.x(), delta.y())
            # Keep the hidden cursor in the widget so looking never runs into a screen edge.
            centre = self.mapToGlobal(self.rect().center())
            QCursor.setPos(centre)
            self._last_mouse = centre
        else:
            scale = 1.0 + 0.002 * abs(self.camera.position[2])
            self.camera.move(0.0, -delta.x() * scale, delta.y() * scale)
            self._last_mouse = current
        self.update()

    def wheelEvent(self, event) -> None:
        step = event.angleDelta().y() / 120.0
        self.camera.move(step * (256.0 if event.modifiers() & Qt.ShiftModifier else 64.0), 0.0, 0.0)
        self.update()

    def keyPressEvent(self, event) -> None:
        if event.isAutoRepeat():
            return
        key = event.key()
        if key == Qt.Key_Z and not event.modifiers():
            self._look_toggled = not self._look_toggled
            self._set_looking(self._look_toggled)
            return
        self._keys.add(key)
        if key in _FLY_KEYS and self._looking:
            self._wake()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if not event.isAutoRepeat():
            self._keys.discard(event.key())
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        self._keys.clear()
        self._look_toggled = False
        self._set_looking(False)
        super().focusOutEvent(event)

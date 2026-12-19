"""The selected map's radar (overview) image and its world placement, for the Play position top view."""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

OVERHEAD = "panorama/images/overheadmaps"
RADAR_PIXELS = 1024  # an overview's scale is world units per pixel of a 1024 px radar


@dataclass(frozen=True)
class Radar:
    map_name: str
    image: QImage
    pos_x: float  # world position of the image's top-left corner
    pos_y: float
    units_per_pixel: float

    def world_rect(self) -> tuple[float, float, float, float]:
        """(left, top, right, bottom) in world units; Y grows up, so bottom < top."""
        width = self.image.width() * self.units_per_pixel
        height = self.image.height() * self.units_per_pixel
        return self.pos_x, self.pos_y, self.pos_x + width, self.pos_y - height


def selected_map_name(addon: str, launch_commands: str) -> str:
    """The map the bottom bar launches: the ``-asset maps/<name>.vmap`` of the launch commands, else the addon's name."""
    match = re.search(r"-asset\s+\S*?([\w.-]+)\.vmap", launch_commands or "")
    name = match.group(1) if match else ""
    return addon if not name or name == "addon_name" else name


def parse_overview(text: str) -> tuple[float, float, float] | None:
    """(pos_x, pos_y, scale) of a resource/overviews/<map>.txt."""
    values = {key.lower(): float(value) for key, value in re.findall(r'"(pos_x|pos_y|scale)"\s+"([-+\d.eE]+)"', text, re.IGNORECASE)}
    if not {"pos_x", "pos_y", "scale"} <= values.keys() or values["scale"] <= 0:
        return None
    return values["pos_x"], values["pos_y"], values["scale"]


def find_radar(map_name: str, game_vpk: str, game_roots: list[str], content_root: str) -> tuple[Radar | None, str]:
    """Loads the radar from the addon's content or game folder, or the game's archive. Returns (radar, why not)."""
    from core.bridge.core import CoreBridge

    if not map_name:
        return None, "No addon is selected in the bottom bar"
    bridge = CoreBridge.instance()
    files = bridge.create_vpk_index()
    for root in (content_root, *game_roots):
        if root and os.path.isdir(root):
            files.add_loose_root(root)
    if game_vpk and os.path.isfile(game_vpk):
        files.mount(game_vpk)
    overview = files.read_bytes(f"resource/overviews/{map_name}.txt")
    placement = parse_overview(overview.decode("utf-8", "replace")) if overview else None
    if placement is None:
        return None, f"No radar placement for {map_name} (resource/overviews/{map_name}.txt)"
    image = QImage()
    for suffix in ("_radar.png", "_radar.tga", "_radar_psd.png", "_radar_tga.png"):
        data = files.read_bytes(f"{OVERHEAD}/{map_name}{suffix}")
        if data and image.loadFromData(data):
            break
    else:
        game_directory = os.path.dirname(os.path.dirname(game_vpk)) if game_vpk else ""
        addon = os.path.basename(game_roots[0]) if game_roots else ""
        for suffix in ("_radar_psd", "_radar_tga", "_radar"):
            texture = bridge.read_compiled_texture(game_directory, addon, f"{OVERHEAD}/{map_name}{suffix}.vtex", maximum_texture_dimension=2048)
            if texture is not None:
                image = QImage(texture.rgba, texture.width, texture.height, QImage.Format.Format_RGBA8888).copy()
                break
    if image.isNull():
        return None, f"No radar image for {map_name} ({OVERHEAD}/{map_name}_radar*)"
    pos_x, pos_y, scale = placement
    return Radar(map_name, image, pos_x, pos_y, scale * RADAR_PIXELS / image.width()), ""


class RadarLoader(QObject):
    """Finds and decodes the radar off the GUI thread (archive mount and texture decode take ~0.3 s); cached per map."""

    loaded = Signal(object, str)  # Radar | None, reason it is missing

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cache: dict[str, tuple[Radar | None, str]] = {}
        self._wanted = ""

    def request(self, map_name: str, game_vpk: str, game_roots: list[str], content_root: str) -> None:
        self._wanted = map_name
        if map_name in self._cache:
            self.loaded.emit(*self._cache[map_name])
            return

        def work() -> None:
            try:
                result = find_radar(map_name, game_vpk, game_roots, content_root)
            except Exception as error:  # a broken archive must not take the window down
                result = (None, f"Could not read the radar: {error}")
            self._cache[map_name] = result
            if map_name == self._wanted:
                self.loaded.emit(*result)  # queued to the GUI thread

        threading.Thread(target=work, name="radar-loader", daemon=True).start()

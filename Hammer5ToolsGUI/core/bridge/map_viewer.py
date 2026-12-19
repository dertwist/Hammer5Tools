"""Python adapter for the Core map viewer exports (``h5t_viewer_*``).

``prepare_map_scene`` reads a source VMAP without OpenGL, so it may run on a worker
thread. Every ``MapViewer`` method needs the OpenGL 4.6 core context the viewer was
created in to be current on the calling thread.
"""

from __future__ import annotations

from dataclasses import dataclass, field


def _native(native_client=None):
    if native_client is not None:
        return native_client
    from core.native import SmartPropNativeClient

    return SmartPropNativeClient()


@dataclass
class MapViewerGroup:
    """A named set of map nodes: ``count`` objects, ``ids`` with everything inside them."""

    name: str
    count: int
    ids: list[str]
    children: list["MapViewerGroup"] = field(default_factory=list)

    @classmethod
    def from_json(cls, value: dict) -> "MapViewerGroup":
        return cls(value["name"], int(value["count"]), list(value["ids"]),
                   [cls.from_json(child) for child in value.get("children", [])])


@dataclass
class MapViewerScene:
    """A prepared map: a scene handle to show once, the outline tree, and what was read."""

    handle: int
    outline: dict
    bounds: tuple[tuple[float, float, float], tuple[float, float, float]]
    meshes: int
    models: int
    markers: int
    diagnostics: list[str] = field(default_factory=list)
    entities: int = 0
    visibility_groups: list[MapViewerGroup] = field(default_factory=list)
    selection_sets: list[MapViewerGroup] = field(default_factory=list)
    hidden: list[str] = field(default_factory=list)


@dataclass
class MapViewerFrame:
    """What one rendered frame did: upload progress, the node ids under finished picks, renderer warnings."""

    loaded: int
    total: int
    picks: list[str | None]
    messages: list[str] = field(default_factory=list)


def addon_of_map(path: str) -> str:
    """The addon a map under ``.../csgo_addons/<addon>/...`` belongs to, or "" for one outside any addon."""
    parts = [part.lower() for part in str(path).replace("\\", "/").split("/")]
    original = str(path).replace("\\", "/").split("/")
    if "csgo_addons" in parts:
        index = parts.index("csgo_addons")
        if index + 1 < len(original):
            return original[index + 1]
    return ""


def prepare_map_scene(path: str, native_client=None) -> MapViewerScene:
    """Reads and flattens a source VMAP for the viewer; safe off the GUI thread."""
    result = _native(native_client).automation_request("h5t_viewer_prepare_json", {"path": str(path)})
    minimum, maximum = result["bounds"]
    return MapViewerScene(
        int(result["scene"]),
        result["outline"],
        (tuple(minimum), tuple(maximum)),
        int(result["meshes"]),
        int(result["models"]),
        int(result["markers"]),
        list(result.get("diagnostics", [])),
        int(result.get("entities", 0)),
        [MapViewerGroup.from_json(group) for group in result.get("visibilityGroups", [])],
        [MapViewerGroup.from_json(group) for group in result.get("selectionSets", [])],
        list(result.get("hidden", [])),
    )


def release_map_scene(scene: MapViewerScene, native_client=None) -> None:
    """Frees a prepared scene that will not be shown."""
    _native(native_client).automation_request("h5t_viewer_release_scene_json", {"scene": scene.handle})


class MapViewer:
    """Owns one native viewer; create, use and close it with its GL context current."""

    def __init__(self, game_directory: str, addon: str = "", native_client=None) -> None:
        self._native = _native(native_client)
        result = self._native.automation_request(
            "h5t_viewer_create_json", {"gameDirectory": str(game_directory), "addon": addon or ""}
        )
        self._handle: int | None = int(result["viewer"])

    def show(self, scene: MapViewerScene) -> int:
        """Starts uploading ``scene``, which the viewer takes over; returns the item count."""
        return int(self._call("h5t_viewer_show_json", {"scene": scene.handle})["total"])

    def render(
        self,
        framebuffer: int,
        width: int,
        height: int,
        eye,
        target,
        *,
        shading: str = "lit",
        grid: bool = True,
        grid_step: float = 16.0,
        budget_ms: int = 12,
        pick: tuple[int, int] | None = None,
        complete_textures: bool = False,
        tools: bool = False,
    ) -> MapViewerFrame:
        """Uploads more of the scene within ``budget_ms`` and draws one frame into ``framebuffer``.

        ``complete_textures`` waits for every texture the frame needs instead of streaming them in
        over later frames, for one-off renders. ``tools`` draws meshes with tool materials
        (clip, trigger, nodraw), which VRF shows opaque.
        """
        request = {
            "framebuffer": int(framebuffer),
            "width": int(width),
            "height": int(height),
            "eye": [float(value) for value in eye],
            "target": [float(value) for value in target],
            "shading": shading,
            "grid": bool(grid),
            "gridStep": float(grid_step),
            "budgetMs": int(budget_ms),
            "completeTextures": bool(complete_textures),
            "tools": bool(tools),
        }
        if pick is not None:
            request["pick"] = [int(pick[0]), int(pick[1])]
        result = self._call("h5t_viewer_render_json", request)
        return MapViewerFrame(
            int(result["loaded"]), int(result["total"]), list(result["picks"]), list(result.get("messages", []))
        )

    def select(self, ids) -> None:
        """Outlines what the given node ids draw, replacing the previous selection."""
        self._call("h5t_viewer_select_json", {"ids": [str(value) for value in ids]})

    def hide(self, ids) -> None:
        """Hides what the given node ids draw, replacing the previous hidden set."""
        self._call("h5t_viewer_hide_json", {"ids": [str(value) for value in ids]})

    def close(self) -> None:
        """Releases the viewer's GPU objects."""
        if self._handle is not None:
            self._native.automation_request("h5t_viewer_destroy_json", {"viewer": self._handle})
            self._handle = None

    def _call(self, export: str, request: dict) -> dict:
        if self._handle is None:
            raise RuntimeError("The map viewer is closed")
        return self._native.automation_request(export, {"viewer": self._handle, **request})

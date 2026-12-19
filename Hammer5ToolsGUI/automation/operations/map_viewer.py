"""Map viewer operations for the CLI: a source map's outline, and an offscreen render to PNG."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from core.bridge.map_viewer import MapViewer, addon_of_map, prepare_map_scene, release_map_scene

# A Qt application has to outlive every GL object made in it, so the one created here stays for the process.
_keep_alive: list = []


def _trim(node: dict, depth: int | None) -> dict:
    if depth is not None and depth <= 0 and node.get("children"):
        return {**{k: v for k, v in node.items() if k != "children"}, "childCount": len(node["children"])}
    children = [_trim(child, None if depth is None else depth - 1) for child in node.get("children", [])]
    return {**node, "children": children} if children else node


def map_outline(path: str, max_depth: int | None = None, include_properties: bool = False) -> dict[str, Any]:
    """The outliner tree of a source .vmap: node ids, classes, labels and entity names, plus what draws."""
    scene = prepare_map_scene(path)
    release_map_scene(scene)
    outline = _trim(scene.outline, max_depth)
    if not include_properties:
        outline = _without_properties(outline)
    return {
        "path": str(path),
        "meshParts": scene.meshes,
        "models": scene.models,
        "markers": scene.markers,
        "entities": scene.entities,
        "visibilityGroups": [_group_summary(group) for group in scene.visibility_groups],
        "selectionSets": [_group_summary(group) for group in scene.selection_sets],
        "hiddenCount": len(scene.hidden),
        "bounds": [list(scene.bounds[0]), list(scene.bounds[1])],
        "diagnostics": scene.diagnostics,
        "outline": outline,
    }


def _group_summary(group) -> dict:
    summary = {"name": group.name, "count": group.count}
    if group.children:
        summary["children"] = [_group_summary(child) for child in group.children]
    return summary


def _without_properties(node: dict) -> dict:
    trimmed = {key: value for key, value in node.items() if key != "properties"}
    if "children" in trimmed:
        trimmed["children"] = [_without_properties(child) for child in trimmed["children"]]
    return trimmed


def render_map(
    path: str,
    output_path: str,
    cs2_path: str,
    addon: str = "",
    width: int = 1280,
    height: int = 720,
    eye=None,
    target=None,
    shading: str = "lit",
    tools: bool = False,
    grid: bool = True,
) -> dict[str, Any]:
    """Renders a source .vmap offscreen with the viewer's renderer and writes a PNG.

    Without ``eye``/``target`` the camera frames the map as the viewer tab does on open.
    """
    from PySide6.QtGui import QGuiApplication, QOffscreenSurface, QOpenGLContext
    from PySide6.QtOpenGL import QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat

    from gui.editors.hammer_viewer.viewport import frame_source_box, source_eye_target, viewer_surface_format
    from gui.editors.smartprop_editor.viewport_3d.camera import Camera

    if not cs2_path:
        raise ValueError("CS2 path is not configured; pass cs2_path")
    if QGuiApplication.instance() is None:
        _keep_alive.append(QGuiApplication([]))
    surface = QOffscreenSurface()
    surface.setFormat(viewer_surface_format())
    surface.create()
    context = QOpenGLContext()
    context.setFormat(viewer_surface_format())
    if not context.create() or not context.makeCurrent(surface):
        raise RuntimeError("Could not create an OpenGL 4.6 core context")
    try:
        version = context.format().majorVersion(), context.format().minorVersion()
        if version < (4, 6):
            raise RuntimeError(f"The viewer needs OpenGL 4.6; the driver gave {version[0]}.{version[1]}")
        framebuffer_format = QOpenGLFramebufferObjectFormat()
        framebuffer_format.setAttachment(QOpenGLFramebufferObject.CombinedDepthStencil)
        framebuffer = QOpenGLFramebufferObject(width, height, framebuffer_format)
        scene = prepare_map_scene(path)
        viewer = MapViewer(os.path.join(cs2_path, "game"), addon or addon_of_map(path))
        try:
            camera = Camera()
            camera.aspect = width / max(1, height)
            if scene.bounds[0] != scene.bounds[1]:
                frame_source_box(camera, *scene.bounds)
            framed_eye, framed_target = source_eye_target(camera)
            eye = list(eye) if eye else framed_eye
            target = list(target) if target else framed_target
            total = viewer.show(scene)
            messages: list[str] = []
            for _ in range(total + 2):
                frame = viewer.render(
                    framebuffer.handle(), width, height, eye, target,
                    shading=shading, grid=grid, tools=tools, budget_ms=1000, complete_textures=True,
                )
                messages.extend(frame.messages)
                if frame.loaded >= frame.total:
                    break
            # One more frame once everything is uploaded, so every texture it needs is complete.
            frame = viewer.render(
                framebuffer.handle(), width, height, eye, target,
                shading=shading, grid=grid, tools=tools, complete_textures=True,
            )
            messages.extend(frame.messages)
            image = framebuffer.toImage()
        finally:
            viewer.close()
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        if not image.save(str(output)):
            raise RuntimeError(f"Could not write {output}")
    finally:
        context.doneCurrent()
    return {
        "path": str(path),
        "output_path": str(output),
        "width": width,
        "height": height,
        "eye": eye,
        "target": target,
        "meshParts": scene.meshes,
        "models": scene.models,
        "markers": scene.markers,
        "diagnostics": scene.diagnostics,
        "rendererMessages": messages[:50],
    }

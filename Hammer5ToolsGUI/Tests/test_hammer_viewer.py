import math

import pytest

from automation.operations.map_viewer import _trim, _without_properties
from core.bridge.map_viewer import addon_of_map
from gui.editors.hammer_viewer.viewport import frame_source_box, source_eye_target
from gui.editors.smartprop_editor.viewport_3d.camera import Camera


def _outline():
    return {
        "id": "root",
        "label": "worldspawn",
        "properties": {"classname": "worldspawn"},
        "children": [
            {"id": "group", "label": "Group", "children": [{"id": "leaf", "label": "prop", "properties": {"model": "m"}}]},
        ],
    }


def test_trim_collapses_deep_nodes_into_a_child_count():
    trimmed = _trim(_outline(), 1)

    group = trimmed["children"][0]
    assert "children" not in group
    assert group["childCount"] == 1
    assert _trim(_outline(), None) == _outline()


def test_without_properties_strips_every_level():
    stripped = _without_properties(_outline())

    assert "properties" not in stripped
    assert "properties" not in stripped["children"][0]["children"][0]


def test_camera_frames_a_source_box_looking_at_its_centre():
    camera = Camera()
    frame_source_box(camera, (0, 0, 0), (100, 200, 300))

    eye, target = source_eye_target(camera)
    assert target == pytest.approx([50, 100, 150], abs=1e-3)
    assert math.dist(eye, target) > math.dist((0, 0, 0), (50, 100, 150))


def test_addon_of_map_reads_the_addon_folder():
    assert addon_of_map(r"E:\cs2\content\csgo_addons\de_lighthouse\maps\de_lighthouse.vmap") == "de_lighthouse"
    assert addon_of_map("/cs2/content/csgo/maps/test.vmap") == ""

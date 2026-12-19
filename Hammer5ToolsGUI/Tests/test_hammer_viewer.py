import math

from automation.operations.map_viewer import _trim, _without_properties
from gui.editors.hammer_viewer.viewport import FlyCamera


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


def test_camera_frames_a_box_looking_at_its_centre():
    camera = FlyCamera()
    camera.frame((0, 0, 0), (100, 100, 100))

    target = camera.target()
    direction = [t - p for t, p in zip(target, camera.position)]
    to_centre = [50 - p for p in camera.position]
    cosine = sum(a * b for a, b in zip(direction, to_centre)) / (math.hypot(*direction) * math.hypot(*to_centre))
    assert cosine > 0.999
    assert math.dist(camera.position, (50, 50, 50)) > 50 * math.sqrt(3)

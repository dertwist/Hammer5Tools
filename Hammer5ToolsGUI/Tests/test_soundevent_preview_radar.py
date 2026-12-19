"""Radar background of the Play position window: map choice, overview placement and loading from addon files."""
import pytest
from PySide6.QtGui import QColor, QGuiApplication, QImage

from gui.editors.soundevent_editor.preview.radar import find_radar, parse_overview, selected_map_name


@pytest.fixture(scope="module")
def qt_app():
    return QGuiApplication.instance() or QGuiApplication([])


def test_map_comes_from_the_launch_asset_else_the_addon():
    assert selected_map_name("de_helm", " -addon addon_name -tool hammer -asset maps/addon_name.vmap") == "de_helm"
    assert selected_map_name("de_helm", "-addon de_helm -asset maps/test/de_helm_night.vmap -tools") == "de_helm_night"
    assert selected_map_name("de_helm", "") == "de_helm"


def test_overview_placement_is_read_from_the_text():
    text = '"de_x"\n{\n\t"pos_x"\t\t"-2480.961"\n\t"pos_y"\t"1434.3131" // corner\n\t"scale"\t\t"5.02"\n}'
    assert parse_overview(text) == (-2480.961, 1434.3131, 5.02)
    assert parse_overview('"de_x" { "pos_x" "1" }') is None


def test_radar_loads_from_the_addon_content_and_lines_up(qt_app, tmp_path):
    (tmp_path / "resource" / "overviews").mkdir(parents=True)
    (tmp_path / "resource" / "overviews" / "de_x.txt").write_text('"de_x" { "pos_x" "-1000" "pos_y" "2000" "scale" "4" }')
    (tmp_path / "panorama" / "images" / "overheadmaps").mkdir(parents=True)
    image = QImage(512, 512, QImage.Format.Format_RGBA8888)
    image.fill(QColor(0, 0, 0, 0))
    image.setPixelColor(256, 128, QColor(255, 0, 0))
    image.save(str(tmp_path / "panorama" / "images" / "overheadmaps" / "de_x_radar.png"))

    radar, reason = find_radar("de_x", "", [], str(tmp_path))
    assert radar is not None and reason == ""
    assert radar.units_per_pixel == 8.0  # the overview scale is per pixel of a 1024 px radar
    assert radar.world_rect() == (-1000.0, 2000.0, -1000.0 + 4096, 2000.0 - 4096)
    # The red pixel sits at world (pos_x + 256 * 8, pos_y - 128 * 8).
    x, y = 1048.0, 976.0
    assert radar.image.pixelColor(int((x - radar.pos_x) / 8), int((radar.pos_y - y) / 8)) == QColor(255, 0, 0)


def test_missing_radar_says_why(qt_app, tmp_path):
    radar, reason = find_radar("de_none", "", [], str(tmp_path))
    assert radar is None and "resource/overviews/de_none.txt" in reason
    assert find_radar("", "", [], "")[1] == "No addon is selected in the bottom bar"

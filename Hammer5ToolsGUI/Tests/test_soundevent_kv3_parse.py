"""The .vsndevts parser (Core when available) must match the Python KV3 reader exactly, int/float types included."""
from gui.common import Kv3ToJson
from gui.editors.soundevent_editor.document_model import SoundEventDocument, parse_kv3_text

TEXT = """
weapon.shot =
{
	type = "csgo_mega"
	volume = 1.0
	retrigger_count = 3
	pitch_random_min = -0.05
	enable_retrigger = false
	vsnd_files_track_01 = [ "sounds/weapons/a.vsnd", "sounds/weapons/b.vsnd" ]
	distance_volume_mapping_curve = [ [ 0.0, 1.0, 0.0, 0.0, 2.0, 3.0 ], [ 3000.0, 0.0, 0.0, 0.0, 2.0, 3.0 ] ]
	position = [ 1, 2.5, -3 ]
}
"""


def test_parse_matches_python_reader_including_float_types():
    parsed = parse_kv3_text(TEXT)
    assert parsed == Kv3ToJson(TEXT)
    assert repr(parsed) == repr(Kv3ToJson(TEXT))
    assert isinstance(parsed["weapon.shot"]["volume"], float)
    assert isinstance(parsed["weapon.shot"]["retrigger_count"], int)


def test_document_round_trip_keeps_values():
    document = SoundEventDocument.from_text(TEXT)
    assert SoundEventDocument.from_text(document.to_text()).events == document.events

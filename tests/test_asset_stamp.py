"""Video stays on the keyframe that was drawn from the selected assets."""
import os
import tempfile

from ai_film_editor_nodes.nodes.video.asset_stamp import (
    current_stamp, read_stamp, read_used, video_needs_current_assets, write_stamp,
)


def test_the_stamp_changes_when_the_selected_asset_changes():
    original = current_stamp({"cast_picks": "1:1", "props_redo": ""}, "")
    redrawn = current_stamp({"cast_picks": "1:1", "props_redo": "佛珠:1"}, "")
    assert original != redrawn
    assert current_stamp({"cast_picks": "1:2"}, "") == current_stamp({"cast_picks": "1:2"}, "")


def test_video_waits_for_a_keyframe_that_uses_the_new_asset():
    waiting = video_needs_current_assets(
        {"done": {"3": 1}, "used": {"3": {"props_redo": ""}}, "settings": {"props_redo": "佛珠:1"}},
        "",
    )
    assert "首帧" in waiting
    ready = video_needs_current_assets(
        {"done": {"3": 1}, "used": {"3": {"props_redo": "佛珠:1", "refs": ""}},
         "settings": {"props_redo": "佛珠:1"}},
        "",
    )
    assert ready == ""
    assert "首帧" in video_needs_current_assets({"done": {}, "used": {}, "settings": {}}, "")


def test_a_keyframe_records_the_assets_it_used():
    with tempfile.TemporaryDirectory() as root:
        path = os.path.join(root, "shot_001.json")
        write_stamp(path, "abc", {"cast": ["胖叔"], "props": ["佛珠"], "place": "店面", "view": 1})
        assert read_stamp(path) == "abc"
        assert read_used(path)["cast"] == ["胖叔"]

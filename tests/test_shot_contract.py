"""CPU regression tests for the canonical shot contract."""
import os
import sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(ROOT))

from ai_film_editor_nodes.nodes.video.shot_prompt_contract import (
    build_keyframe_prompt, build_video_prompt, frame_layout, normalize_shot, dependencies_for_shot,
)


def test_place_only_environment_lists_stay_arrays():
    shot = normalize_shot({
        "shot_id": "shot_001",
        "environment": {
            "description": "empty wooden terrace, white walls, ocean horizon",
            "scope": "place_only", "people": [], "props": [],
            "location": "terrace",
        },
    })
    assert shot["environment"]["scope"] == "place_only"
    assert shot["environment"]["people"] == []
    assert shot["environment"]["props"] == []
    assert shot["environment"]["description"] == "empty wooden terrace, white walls, ocean horizon"


def test_structured_facts_and_non_static_camera_are_preserved():
    shot = normalize_shot({
        "shot_id": "shot_001", "scene_id": "scene_warehouse", "character_names": ["Mina"],
        "scene_environment_en": "empty warehouse, steel shelves", "action": "raises the box",
        "business": "thumb rubs the torn label", "emotion": "anxious",
        "micro_expression": "lower eyelid twitches", "gaze": "toward the exit",
        "props_list": ["box"], "prop_interactions": ["grips the box with both hands"],
        "dialogue": "We should leave", "lighting": "cool overhead LEDs",
    })
    assert shot["camera_motion"] == "tracking_shot"
    assert shot["duration_seconds"] if "duration_seconds" in shot else True
    key = build_keyframe_prompt(shot, "cinematic")
    video = build_video_prompt(shot, "cinematic", True)
    for value in ("Mina", "box", "anxious", "lower eyelid twitches", "tracks", "cool overhead LEDs"):
        assert value in key and value in video, value
    assert "We should leave" in key and "do not render dialogue as text" in key.lower()
    assert all(x in video for x in ("Action start", "Action process", "Action end"))


def test_explicit_locked_hold_stays_static_and_dependencies_are_entity_scoped():
    shot = normalize_shot({"shot_id": "shot_7", "scene_id": "scene_a", "camera_motion": "static",
                           "locked_camera": True, "character_names": ["A"], "props_list": ["key"]})
    assert shot["camera_motion"] == "static"
    deps = dependencies_for_shot(shot)
    assert deps == {"scene": ["scene_a"], "characters": ["A"], "props": ["key"], "shot": ["shot_7"]}


def test_neutral_horizontal_motion_is_preserved_without_inventing_direction():
    shot = normalize_shot({"shot_id": "shot_horizontal", "source_shot_text": "横移镜头。",
                           "camera_motion": "pan_horizontal", "camera_motion_source": "script"})
    assert shot["camera_motion"] == "pan_horizontal"
    assert "pans horizontally" in build_video_prompt(shot)


def test_neutral_horizontal_motion_alias_does_not_invent_direction():
    shot = normalize_shot({"camera_motion": "pan", "camera_motion_source": "script"})
    assert shot["camera_motion"] == "pan_horizontal"
    assert "without a prescribed direction" in build_video_prompt(shot)


def test_reaction_hold_is_static_but_object_hold_is_not():
    reaction = normalize_shot({"source_shot_text": "hold on reaction"})
    assert reaction["camera_motion"] == "static"
    assert "locked off" in build_video_prompt(reaction).lower()

    object_action = normalize_shot({"source_shot_text": "hold the cup"})
    assert object_action["camera_motion"] != "static"

    fallback = normalize_shot({})
    assert fallback["camera_motion"] == "pan_horizontal"


def _v3(text, names=()):
    return {"source_shot_text": text, "character_names": list(names)}


def test_camera_mode_is_shared_and_does_not_copy_the_screenplay():
    phone = _v3("中景，手机竖屏内框。海面。他抬眼看镜头。", ["甲"])
    inset = _v3("画中画。主画面在店里，另一处在手机小窗里。", ["甲"])
    split = _v3("分屏。左：柜台。右：手机里的另一处。", ["甲", "乙"])
    plain = _v3("特写，俯拍固定。一张手写账单。花字留到后期。", [])
    title = _v3("片名卡。黑底。", [])
    assert frame_layout(phone) == "phone"
    assert frame_layout(inset) == "pip"
    assert frame_layout(split) == "split"
    assert frame_layout(plain) == ""
    assert frame_layout(title) == "title"
    for shot in (phone, inset, split, plain, title):
        key = build_keyframe_prompt(shot)
        video = build_video_prompt(shot)
        assert "vertical 9:16" in key and "vertical 9:16" in video
        assert "花字" in key and "花字" in video
        assert "Bangkok" not in key and "6000K" not in key
        assert "胖叔" not in key and "小舟" not in key
    assert "vertical phone screen" in build_keyframe_prompt(phone)
    assert "picture in picture" in build_video_prompt(inset)
    assert "split screen" in build_keyframe_prompt(split)
    assert "Frame mode" not in build_keyframe_prompt(plain)
    assert "title card" in build_keyframe_prompt(title)


def test_plain_shot_keeps_the_frame_mode_without_a_special_camera():
    shot = normalize_shot({"shot_id": "shot_009", "source_text": "The brass lever is beside the red wool coat."})
    assert frame_layout(shot) == ""
    prompt = build_video_prompt(shot)
    assert "vertical 9:16" in prompt
    assert "Bangkok" not in prompt


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)

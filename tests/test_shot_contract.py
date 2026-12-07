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


def test_v3_phone_split_and_shop_frames_are_shared_by_image_and_video():
    phone = _v3("中景，手机竖屏内框。曼谷刚天亮，灰蓝海面。胖叔抬眼看镜头。这么晚还打过来，出事了？", ["胖叔"])
    later = _v3("中景，手机竖屏内框。胖叔用食指在桌上点四下。就四步：看方向、算家底、用对资源、长本事。", ["胖叔"])
    split = _v3("分屏。左：两人挤在收银台前。右：胖叔坐进藤椅。", ["小宇", "小舟", "胖叔"])
    costs = _v3("分屏。左手机屏，胖叔一根一根数。右：小宇把一单的账拆开，计算器。到手两块二。", ["胖叔", "小宇"])
    shop = _v3("特写，俯拍固定。收银台上一张手写账单：房租 1800、人工 900、水电 300。花字“21:47 打烊”", [])
    door = _v3("全景，门外反打。卷帘门往上拉，橙光铺进来。", ["小宇", "小舟"])
    title = _v3("片名卡。黑底，金属立体字片名淡入。", [])
    assert frame_layout(phone) == "phone"
    assert frame_layout(later) == "pip"
    assert frame_layout(split) == "split"
    assert frame_layout(costs) == "split_phone_calc"
    assert frame_layout(shop) == "shop"
    assert frame_layout(door) == "door"
    assert frame_layout(title) == "title"
    for shot in (phone, later, split, costs, shop, door):
        key = build_keyframe_prompt(shot)
        video = build_video_prompt(shot)
        assert "Vertical 9:16" in key and "Vertical 9:16" in video
        assert "花字" in key
    assert "Vertical 9:16" in build_keyframe_prompt(title)
    assert "thin bezel" in build_keyframe_prompt(phone)
    assert "picture-in-picture" in build_video_prompt(later)
    assert "Left is the shop" in build_keyframe_prompt(split)
    assert "handwritten per-order" in build_keyframe_prompt(costs)
    assert "6000K" in build_keyframe_prompt(shop) and "Bangkok is not" in build_video_prompt(shop)
    assert "3000K" in build_keyframe_prompt(door)
    assert "solid black" in build_keyframe_prompt(title).lower()
    assert "startles her" in build_video_prompt(split)


def test_unrelated_shot_does_not_pick_up_the_vertical_film_frame():
    shot = normalize_shot({"shot_id": "shot_009", "source_text": "The brass lever is beside the red wool coat."})
    assert frame_layout(shot) == ""
    assert "9:16" not in build_keyframe_prompt(shot)
    assert "Bangkok" not in build_video_prompt(shot)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)

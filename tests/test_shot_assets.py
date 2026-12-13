"""Each shot can pick its own people, props, and place."""
from ai_film_editor_nodes.nodes.director.shot_assets import (
    apply_shot_assets, assignment_matches, parse_name_lists, parse_places,
)
from ai_film_editor_nodes.nodes.video.shot_keyframe_node import pick_scene_image
from ai_film_editor_nodes.webui import graphs
import torch


def test_one_shot_keeps_the_people_the_customer_ticked():
    shots = apply_shot_assets(
        [
            {"shot_id": "shot_001", "character_names": ["胖叔"], "props_list": ["佛珠"], "scene_name": "店面"},
            {"shot_id": "shot_002", "character_names": ["兼职女生"], "props_list": [], "scene_name": "店面"},
        ],
        {
            "shot_cast": "shot_001: 胖叔,老板",
            "shot_props": "shot_001:",
            "shot_place": "shot_001: 仓库:2",
        },
    )
    assert shots[0]["character_names"] == ["胖叔", "老板"]
    assert shots[0]["props_list"] == []
    assert shots[0]["scene_name"] == "仓库"
    assert shots[0]["scene_view"] == 2
    assert shots[0]["_picked"] is True
    assert shots[1]["character_names"] == ["兼职女生"]
    assert "_picked" not in shots[1]


def test_empty_people_is_a_real_choice():
    assert parse_name_lists("shot_002:\nshot_003: 账本") == {"shot_002": [], "shot_003": ["账本"]}
    assert parse_places("shot_001: 后厨:3") == {"shot_001": ("后厨", 3)}


def test_a_new_assignment_does_not_match_an_old_keyframe():
    shot = {"character_names": ["老板"], "props_list": [], "scene_name": "仓库", "_picked": True}
    assert assignment_matches({"cast": ["胖叔"], "props": ["佛珠"], "place": "店面", "view": 1}, shot) is False
    assert assignment_matches({"cast": ["老板"], "props": [], "place": "仓库", "view": 2}, shot) is True
    assert assignment_matches(None, {"character_names": ["胖叔"]}) is True
    assert assignment_matches(None, {"_picked": True}) is False


def test_the_shot_can_use_a_different_place_picture():
    views = [torch.zeros(2, 8, 8, 3), torch.ones(2, 8, 8, 3), None]
    image, index, view = pick_scene_image(
        views,
        {"shot_id": "shot_001", "scene_name": "仓库", "scene_view": 2},
        ["店面", "仓库"],
        {},
    )
    assert index == 1
    assert view == 1
    assert float(image.mean()) == 1.0


def test_the_graph_hands_each_shot_its_own_assets():
    prompt, _ = graphs.build_prompt(
        4, "p", {"shot_cast": "shot_001: 胖叔", "shot_place": "shot_001: 仓库:2"}, "out",
    )
    loader = prompt["1"]["inputs"]
    assert loader["shot_cast"] == "shot_001: 胖叔"
    assert loader["shot_place"] == "shot_001: 仓库:2"
    keyframes, _ = graphs.build_prompt(3, "p", {}, "out")
    assert keyframes["11"]["inputs"]["scenes_json"] == ["2", 0]

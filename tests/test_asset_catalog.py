"""Customers can add or remove one asset without touching the others."""
from ai_film_editor_nodes.nodes.director.asset_catalog import (
    merge_cast, merge_props, merge_scenes, parse_catalog,
)


def test_add_and_remove_leave_the_other_assets_in_place():
    catalog = parse_catalog({
        "cast_removed": ["兼职女生"],
        "cast_added": [{"name": "老板", "look": "中年男人，白衬衫"}],
        "scene_added": [{"name": "仓库", "look": "空仓库，一盏灯"}],
        "prop_removed": ["佛珠"],
    })
    cast = merge_cast(
        [{"name": "胖叔", "appearance_en": "花衬衫"}, {"name": "兼职女生", "appearance_en": "学生"}],
        catalog,
    )
    scenes = merge_scenes([{"scene_name": "店面", "environment_prompt_en": "小店"}], catalog)
    props = merge_props([{"name": "佛珠"}, {"name": "账本"}], catalog)
    assert [item["name"] for item in cast] == ["胖叔", "老板"]
    assert cast[1]["appearance_en"] == "中年男人，白衬衫"
    assert [item["scene_name"] for item in scenes] == ["店面", "仓库"]
    assert [item["name"] for item in props] == ["账本"]

"""The four screenplay boxes stay separate until analysis joins them."""
from ai_film_editor_nodes.nodes.director.screenplay_sections import (
    analysis_script, compose, section_guide, split_sections,
)
from ai_film_editor_nodes.nodes.director.screenplay_source_units import (
    film_shot_count, source_units_with_offsets,
)
from ai_film_editor_nodes.webui.graphs import build_prompt


def test_a_single_plot_box_is_unchanged():
    assert compose("甲走进房间。") == "甲走进房间。"
    assert analysis_script({"script": "甲走进房间。"}) == "甲走进房间。"
    assert section_guide("甲走进房间。") == ""


def test_boxes_join_under_their_own_headings_and_shots_come_from_camera():
    script = compose(
        "01 甲抬头。\n甲：走。",
        "01 | 3s | 近景 | 平视固定 | 他抬头。 | 甲：走。 | （无）\n"
        "02 | 5s | 中景 | 分屏 | 左边柜台，右边手机。 | （无） | （无）",
        "店内。冷白顶光。",
        "账单、计算器、纸箱板。",
    )
    found = split_sections(script)
    assert found["剧情"].startswith("01 甲抬头")
    assert "冷白顶光" in found["场景"]
    assert "计算器" in found["道具"]
    assert "frame layout" in section_guide(script)
    assert film_shot_count(script, 180, 15) == 2
    units = source_units_with_offsets(script)
    shots = [unit for unit in units if unit.get("is_explicit_shot")]
    assert [unit["shot_number"] for unit in shots] == [1, 2]
    assert all("分屏" in unit["text"] or "他抬头" in unit["text"] for unit in shots)
    context = "\n".join(unit["text"] for unit in units if unit.get("is_context"))
    assert "甲抬头" in context and "纸箱板" in context


def test_cast_sheet_and_scene_schedule_are_context_not_shots():
    script = (
        "1.1 人物表\n"
        "编号 R1 小宇：二十五岁，伦敦郊区小超市合伙人、管外卖。R2 小舟：小宇女朋友，管收银。\n"
        "1.2 场次表\n"
        "S1 店内 22:05 — 对账：净利一万二，卡里零。\n"
        "场 2：S3 店门口 22:20 — 五家店都在赚，都没存下。\n"
        "场 5：S1 + S2 夜 / 清晨 — 铁律：剩四只能变资产，不能变成本。\n"
        "动作：小舟低头对账，手指按在账单最后一行。\n"
        "光线：冷白 6000K\n"
        "台词：小舟“这个月净利，一万二。”\n"
    )
    units = source_units_with_offsets(script)
    context = "\n".join(unit["text"] for unit in units if unit.get("is_context"))
    shots = [unit["text"] for unit in units if not unit.get("is_context")]
    assert "人物表" in context and "场次表" in context and "场 2" in context
    assert shots and shots[0].startswith("动作：")
    assert all(not text.startswith("场 ") and "人物表" not in text for text in shots)


def test_analysis_graph_receives_the_joined_screenplay():
    prompt, _labels = build_prompt(1, "afe_project", {
        "script": "甲说话。",
        "script_scene": "夜间的店。",
    }, "/tmp/afe_project")
    raw = prompt["1"]["inputs"]["raw_script"]
    assert raw.startswith("# 剧情")
    assert "# 场景\n夜间的店。" in raw

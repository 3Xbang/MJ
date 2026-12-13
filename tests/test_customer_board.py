"""A customer storyboard replaces the shot list. Rules stay text for the model."""
from ai_film_editor_nodes.nodes.director.customer_board import (
    job_script, rules_clause, split_customer_board, split_ruled_prompts,
)
from ai_film_editor_nodes.nodes.director.screenplay_source_units import film_shot_count
from ai_film_editor_nodes.nodes.director.script_analysis_session import script_signature
from ai_film_editor_nodes.nodes.video.shot_prompt_contract import (
    build_keyframe_prompt, build_video_prompt,
)

SAMPLE = """
先把风格句粘在最前。续段不要删掉接上段。
第 01 段　镜 01　0 到 3 秒（生成 5 秒，裁 3 秒）
俯拍账单。
第 05 段　镜 05 第 1 段／共 2 段　14 到 19 秒
他开口。结尾不要收势。
第 06 段　镜 05 第 2 段／共 2 段　19 到 20 秒
接上段，把后半句说完。
"""


def test_segments_group_by_shot_and_the_preamble_stays_rules():
    board = split_customer_board(SAMPLE)
    assert "风格句" in board["rules"]
    assert "第 01 段" not in board["rules"]
    assert len(board["shots"]) == 2
    assert board["shots"][0]["duration"] == 3
    assert board["shots"][1]["prompts"] == ["他开口。结尾不要收势。", "接上段，把后半句说完。"]
    assert board["shots"][1]["duration"] == 6


def test_a_mirror_heading_keeps_its_number_and_seconds():
    board_text = (
        "先看规则。\n"
        "镜 43  5 秒  中景  固定\n"
        "场景：S1 店内\n"
        "动作：小舟对账。\n"
        "镜 44  6 秒  全景  反打固定\n"
        "场景：S3 店门口\n"
        "人物：R1、R2\n"
        "道具：P21 卷帘门\n"
        "动作：卷帘门从半开位拉起，两个人并肩站着。\n"
        "光线：冷暖交集\n"
        "台词：胖叔画外音“换行业，不换道理。”\n"
    )
    board = split_customer_board(board_text)
    assert "先看规则" in board["rules"]
    assert [shot["shot_number"] for shot in board["shots"]] == [43, 44]
    assert [shot["duration"] for shot in board["shots"]] == [5, 6]
    assert "反打固定" in board["shots"][1]["prompts"][0]
    assert "卷帘门" in board["shots"][1]["prompts"][0]
    script = job_script({"script": "甲说话。", "script_board": board_text})
    assert "### 镜头 044（6 秒）" in script
    assert "### 镜头 025" not in script
    assert film_shot_count(script, 180, 15) == 2


def test_a_customer_board_is_the_shot_list_and_rules_are_not_hardcoded():
    script = job_script({
        "script": "甲说话。",
        "script_camera": "01 | 3s | 近景\n02 | 5s | 中景",
        "script_board": SAMPLE,
    })
    assert "01 | 3s" not in script
    assert "接上段，把后半句说完。" in script
    assert film_shot_count(script, 180, 15) == 2
    assert "风格句" not in rules_clause("")
    clause = rules_clause("画面不要字幕。", boundaries_fixed=True)
    assert clause.endswith("画面不要字幕。")
    assert "boundaries already given" in clause


def test_no_board_leaves_the_script_and_its_signature_unchanged():
    assert job_script({"script": "甲走进房间。"}) == "甲走进房间。"
    plain = script_signature("甲。", 2, 15, "ep")
    assert script_signature("甲。", 2, 15, "ep", customer_board="") == plain
    assert script_signature("甲。", 2, 15, "ep", customer_board="不要字幕") != plain
    same = job_script({"script": "甲走进房间。", "script_board": "画面不要字幕。"})
    assert same == "甲走进房间。"


def test_ruled_prompts_keep_one_piece_per_segment():
    raw = "风格。\n俯拍账单。\n---\n风格。\n接上段，把后半句说完。"
    assert split_ruled_prompts(raw, 2) == ["风格。\n俯拍账单。", "风格。\n接上段，把后半句说完。"]
    assert split_ruled_prompts("只有一段", 2) == []


def test_a_supplied_prompt_is_copied_whole():
    shot = {"generation_prompts": ["接上段，同一机位。右侧留白。"], "director_notes": "分屏"}
    assert build_video_prompt(shot) == "接上段，同一机位。右侧留白。"
    assert build_keyframe_prompt(shot) == "接上段，同一机位。右侧留白。"
    assert "Frame mode" not in build_video_prompt(shot)


def test_a_ruled_prompt_that_swallowed_the_rules_keeps_the_segment():
    segment = "俯拍，一只手在账单上画线。店内，没有人。"
    shot = {
        "customer_prompts": [segment],
        "generation_prompts": [segment + " " + ("场景说明。" * 40)],
    }
    assert build_keyframe_prompt(shot) == segment
    assert build_video_prompt(shot) == segment


def test_a_short_rule_sentence_stays_on_the_segment():
    segment = "俯拍，一只手在账单上画线。"
    ruled = segment + " 画面右侧三分之一留白。"
    shot = {"customer_prompts": [segment], "generation_prompts": [ruled]}
    assert build_keyframe_prompt(shot) == ruled

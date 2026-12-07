"""Regression tests for script scene detection (no GPU needed).  python tests/test_scene_map.py"""
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
spec = importlib.util.spec_from_file_location(
    "parser_mod", os.path.join(os.path.dirname(HERE), "nodes", "director", "script_full_parser_node.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def names(text):
    return [m._header_to_scene_name(s["sample_header"]) for s in m._build_scene_map(text)]


def test_title_sequence_before_first_scene_is_its_own_scene():
    script = ("电影剧本：测试\n视觉风格：3D\n"
              "【片头：悬念与定调】\n[黑屏]\n黑暗中一束顶光照亮拨弄佛珠的手。\n"
              "【场景 A：伦敦社区超市 - 下午】\n[内景]\n小宇站在台前。\n"
              "【场景 B：泰国海边别墅 - 白天】\n[外景]\n胖叔喝茶。\n"
              "【场景 A：伦敦社区超市 - 连续】\n小舟走来。")
    sm = m._build_scene_map(script)
    assert len(sm) == 5, [s["sample_header"] for s in sm]
    assert "片头" in sm[1]["sample_header"]
    assert "SCREENPLAY PREAMBLE" in sm[0]["sample_header"]
    assert "视觉风格" in sm[0]["source_text"]
    assert sm[0]["source_blocks"][0]["source_start"] == 0
    assert sm[0]["source_blocks"][0]["source_end"] > sm[0]["source_blocks"][0]["source_start"]
    assert "佛珠" in sm[2]["source_text"] and "超市" not in sm[2]["source_text"]
    assert "小宇" in sm[3]["source_text"] and "小舟" in sm[3]["source_text"]     # A + A-continued merged
    assert "胖叔喝茶" in sm[4]["source_text"]


def test_prologue_and_epilogue_words():
    assert len(names("【序幕】\n夜。\n【场景一：街】\n人。\n【尾声】\n字幕。")) == 3
    assert len(names("【Prologue】\nNight.\nINT. KITCHEN - DAY\nBob.\n")) == 2


def test_existing_formats_unchanged():
    assert len(names("【场景 A：超市】\n甲。\n【场景 B：海边】\n乙。\n【场景 A：超市 - 连续】\n甲。")) == 2
    assert len(names("INT. KITCHEN - DAY\nBob.\nEXT. GARDEN - DAY\nAnn.")) == 2
    assert len(names("第一场：办公室\n开会。\n第二场：走廊\n对话。")) == 2
    assert names("他走进房间。") == ["Unnamed Location"]


def test_a_word_inside_a_sentence_is_not_a_header():
    assert len(names("【场景A：家】\n结尾的时候他笑了，开场很安静。\n【场景B：路】\n走。")) == 2


def test_line_anchored_and_markdown_scene_headings_preserve_locations():
    sm = m._build_scene_map(
        "### Scene A - Harbor\nA boat waits.\n"
        "SCENE 1\nA bell rings.\n"
        "场景 2 - Warehouse\nA door closes.\n")
    assert len(sm) == 3, [scene["sample_header"] for scene in sm]
    assert all(scene["section_type"] == "location_scene" for scene in sm)
    assert "Harbor" in names("### Scene A - Harbor\nA boat waits.")[0]


def test_multi_location_montage_gets_independent_source_blocks():
    sm = m._build_scene_map(
        "[QUICK FLASH]\n"
        "LOCATION: Harbor - NIGHT\nA wet crate.\n"
        "LOCATION: Rooftop - NIGHT\nA blinking sign.\n")
    assert len(sm) == 2, [scene["sample_header"] for scene in sm]
    assert all(scene["section_type"] == "montage" for scene in sm)
    assert "wet crate" in sm[0]["source_text"] and "blinking sign" not in sm[0]["source_text"]
    assert "blinking sign" in sm[1]["source_text"]


def test_semantic_cues_are_independent_blocks_and_keep_source_order():
    script = "【片头：定调】\\n[黑屏]\\nA hand turns a bead.\\n[快速闪切]\\nthree rapid inserts.\\n【场景 A：Workshop - Day】\\nA worker looks up.\\n【场景 B：Garden - Day】\\nA bird calls.\\n【场景 A：Workshop - Continuous】\\nThe worker moves.\\n[淡出]\\n"
    sm = m._build_scene_map(script)
    kinds = [s["section_type"] for s in sm]
    assert "transition" in kinds and "montage" in kinds, kinds
    block_ids = [b["source_block_id"] for s in sm for b in s["source_blocks"]]
    assert sorted(block_ids) == [
        f"block_{i:03d}" for i in range(1, len(block_ids) + 1)
    ]
    locations = [s for s in sm if s["section_type"] == "location_scene"]
    assert len(locations) == 2
    assert len(locations[0]["source_blocks"]) == 2


def test_source_block_text_is_not_truncated():
    body = "detail " * 700
    sm = m._build_scene_map("【场景 A：Room】\\n" + body)
    assert len(sm[0]["source_text"]) > 2500


def test_generic_screenplay_cues_are_semantic_blocks():
    script = ("TITLE SEQUENCE\nA title card appears.\n"
              "MONTAGE\nThree rapid inserts.\n"
              "INT. KITCHEN - DAY\nA cook turns.\n"
              "CUT TO:\nEXT. GARDEN - DAY\nA bird calls.\n"
              "FADE OUT\n")
    sm = m._build_scene_map(script)
    kinds = [scene["section_type"] for scene in sm]
    assert kinds[:2] == ["title_sequence", "montage"], kinds
    assert kinds.count("location_scene") == 2, kinds
    assert "transition" in kinds, kinds


def test_duplicate_verbatim_source_text_is_blocked():
    source = "She turns.\nShe turns."
    fragment, error = m._validated_source_fragment(
        source, "She turns.", {"source_shot_text": "She turns."})
    assert fragment == ""
    assert "multiple source spans" in error


def test_unbracketed_chinese_cues_and_alternating_locations_keep_order():
    script = ("片头\n标题卡出现。\n"
              "【场景 A：厨房】\n甲端起杯子。\n"
              "快速闪切\n雨夜街道。\n"
              "【场景 B：花园】\n乙抬头。\n"
              "【场景 A：厨房】\n甲放下杯子。\n"
              "尾声\n画面淡出。\n")
    sm = m._build_scene_map(script)
    assert [scene["section_type"] for scene in sm][:3] == [
        "title_sequence", "location_scene", "montage"
    ]
    assert any(scene["section_type"] == "epilogue" for scene in sm)
    locations = [scene for scene in sm if scene["section_type"] == "location_scene"]
    assert len(locations) == 2
    assert len(locations[0]["source_blocks"]) == 2
    ordered_blocks = [block for scene in sm for block in scene["source_blocks"]]
    assert sorted(block["source_block_id"] for block in ordered_blocks) == [
        f"block_{i:03d}" for i in range(1, len(ordered_blocks) + 1)
    ]
    assert [block["source_block_id"] for block in locations[0]["source_blocks"]] == [
        "block_002", "block_005"
    ]
    assert [block["source_block_id"] for block in locations[1]["source_blocks"]] == ["block_004"]
    assert "快速闪切" in next(scene for scene in sm if scene["section_type"] == "montage")["sample_header"]


def test_generic_unlisted_cues_and_canonical_location_identity():
    sm = m._build_scene_map(
        "OPENING IMAGE: a title card.\nA logo appears.\n"
        "OPEN ON: EXT. HARBOR - NIGHT\nA boat waits.\n"
        "FADE TO BLACK\nThe screen goes dark.\n"
        "EXT. HARBOR - CONTINUOUS\nThe boat moves.\n"
        "FLASHBACK - INT. WAREHOUSE - DAY\nA lever turns.\n"
    )
    assert [scene["section_type"] for scene in sm] == [
        "title_sequence", "location_scene", "transition", "location_scene"
    ], [scene["sample_header"] for scene in sm]
    harbor = [scene for scene in sm if "HARBOR" in scene["sample_header"]]
    assert len(harbor) == 1
    assert len(harbor[0]["source_blocks"]) == 2
    assert "HARBOR" in harbor[0]["sample_header"]
    assert any("WAREHOUSE" in scene["sample_header"] for scene in sm)


def test_phase1_fact_conflict_and_phase2_hallucination_are_rejected():
    source = "Mina reaches for the brass lever and smiles."
    conflict = m._phase1_fact_validation_errors(
        {"character_names": ["Mina"], "action": "Mina runs away", "props_list": ["brass lever"]},
        source, source,
    )
    assert any("action" in error for error in conflict), conflict
    hallucination = m._fact_validation_errors(
        {"action": "Mina runs away", "weather": "snowy", "dialogue": "I am in Paris"},
        source, source, "Phase 2",
    )
    assert {"action", "weather", "dialogue"}.issubset(
        {error.split(" fact ", 1)[0].split()[-1] for error in hallucination}
    ), hallucination


    source = "She turns.\nShe sits."
    fragment, error = m._validated_source_fragment(
        source, "", {"source_start": 3, "source_end": 12, "source_shot_text": "She turns."}
    )
    assert fragment == ""
    assert "do not match" in error

    fragment, error = m._validated_source_fragment(
        source, "", {"source_start": 1, "source_end": 12}
    )
    assert fragment == ""
    assert "boundaries" in error

    fragment, error = m._validated_source_fragment(
        source, "", {"source_start": 0, "source_end": 10}
    )
    assert fragment == "She turns."
    assert error == ""


def test_ascii_bracketed_title_sections_are_separate_blocks():
    script = ("[Title]\nA title card appears.\n"
              "[Prologue]\nA hand turns a bead.\n"
              "INT. HALL - DAY\nA door opens.\n"
              "[Epilogue]\nThe image fades out.\n")
    sm = m._build_scene_map(script)
    assert [scene["section_type"] for scene in sm] == [
        "title_sequence", "prologue", "location_scene", "epilogue"
    ], [scene["sample_header"] for scene in sm]
    assert "title card" in sm[0]["source_text"]
    assert "door opens" in sm[2]["source_text"]


def test_ascii_bracketed_title_sequence_does_not_swallow_location():
    sm = m._build_scene_map("[TITLE SEQUENCE]\nLogo.\n[场景 A：Harbor]\nA boat waits.")
    assert len(sm) == 2
    assert sm[0]["section_type"] == "title_sequence"
    assert sm[1]["section_type"] == "location_scene"


def test_generic_open_on_and_intercut_cues_preserve_alternating_locations():
    sm = m._build_scene_map(
        "OPEN ON: EXT. HARBOR - NIGHT\nA boat waits.\n"
        "SMASH CUT TO:\nINT. WORKSHOP - DAY\nA lever turns.\n"
        "INTERCUT\nEXT. HARBOR - NIGHT\nThe boat moves.\n")
    assert len(sm) == 4, [scene["sample_header"] for scene in sm]
    assert [scene["section_type"] for scene in sm] == [
        "location_scene", "transition", "location_scene", "transition"
    ]
    assert "HARBOR" in sm[0]["sample_header"]
    assert len(sm[0]["source_blocks"]) == 2


def test_dialogue_lines_do_not_create_scene_boundaries():
    sm = m._build_scene_map(
        "INT. ROOM - DAY\nJOHN: Hello, stay here.\nMARY: Run!\n"
        "EXT. STREET - NIGHT\nJOHN: I am outside.\nMARY: Wait!\n"
    )
    assert len(sm) == 2, [scene["sample_header"] for scene in sm]
    assert all(scene["section_type"] == "location_scene" for scene in sm)
    assert "JOHN: Hello" in sm[0]["source_text"]
    assert "MARY: Wait" in sm[1]["source_text"]


def test_scene_environment_rejects_generic_worker_contamination():
    from ai_film_editor_nodes.nodes.analyzer.scene_analyzer_node import validate_empty_scene_prompt
    assert validate_empty_scene_prompt("a worker holding a cup in a kitchen")
    assert validate_empty_scene_prompt("a mechanic with a wrench in a garage")
    assert validate_empty_scene_prompt("a technician with toolbox in workshop")
    assert validate_empty_scene_prompt("a mechanic uses wrench in a garage")
    assert validate_empty_scene_prompt("a locksmith manipulating a device in a workshop")
    assert validate_empty_scene_prompt("a locksmith calibrates a device in a workshop")
    assert validate_empty_scene_prompt("a worker with an unlisted device")
    assert not validate_empty_scene_prompt("an orange takeout box with water")
    assert not validate_empty_scene_prompt("a red taillight reflection crossing wet asphalt")
    assert not validate_empty_scene_prompt("a shelf of canned tomatoes beside a trash can")
    assert not validate_empty_scene_prompt("empty street at night, no people, wet asphalt")
    assert not validate_empty_scene_prompt("the kitchen scene is lit by cool fluorescent tubes")
    assert validate_empty_scene_prompt("people walking through the kitchen")


def test_unlisted_article_free_occupation_relations_are_rejected():
    from ai_film_editor_nodes.nodes.analyzer.scene_analyzer_node import validate_empty_scene_prompt
    assert validate_empty_scene_prompt("Technician inspects machinery in workshop")
    assert validate_empty_scene_prompt("Security officer stands beside equipment")
    assert not validate_empty_scene_prompt("Steel beams support the glass roof")


def test_place_possession_is_not_treated_as_an_action():
    from ai_film_editor_nodes.nodes.analyzer.scene_analyzer_node import validate_empty_scene_prompt
    prompts = (
        "Left side has a large rectangular patch of natural light from a window, creating a bright spot on the ground.",
        "Shallow gray honed stone floor. Six thousand Kelvin cold white LED flat panel lights on the ceiling. "
        "Left side has a large rectangular patch of natural light. "
        "Four rows of white metal shelves filled with red kidney bean cans. "
        "black pens appear in specific shots. "
        "An orange takeout box with water droplets on the lid, placed on the curb without text or logo.",
        "A wide-angle view of the packing station. White thermal printer with a sheet of paper extending from it. "
        "A large window on the left with natural light filtering in.",
        "Sunlight filters through coconut leaves, casting dappled shadows on the floor. "
        "A black smartphone and a teacup are on the table. The atmosphere is warm and tropical.",
    )
    for prompt in prompts:
        assert not validate_empty_scene_prompt(prompt), prompt
    assert validate_empty_scene_prompt("he has a bag in the kitchen")
    assert validate_empty_scene_prompt("a worker has a cup")
    assert validate_empty_scene_prompt("Machinery hums in workshop")


def test_article_free_non_structural_subject_actions_are_rejected():
    from ai_film_editor_nodes.nodes.analyzer.scene_analyzer_node import validate_empty_scene_prompt
    for prompt in (
        "Crane hums beside warehouse",
        "Machinery hums in workshop",
        "Equipment vibrates beside the loading bay",
    ):
        assert validate_empty_scene_prompt(prompt), prompt
    for prompt in (
        "steel counters",
        "glass roofs",
        "Steel beams support the glass roof",
        "Windows overlook the courtyard",
        "empty terrace, rosewood prayer beads, daylight",
    ):
        assert not validate_empty_scene_prompt(prompt), prompt


def test_embedded_intercut_and_flashback_locations_keep_physical_identity():
    sm = m._build_scene_map(
        "INTERCUT WITH EXT. HARBOR - NIGHT\nA boat waits.\n"
        "FLASHBACK - INT. WAREHOUSE - DAY\nA lever turns.\n"
        "EXT. HARBOR - CONTINUOUS\nThe boat moves.\n"
    )
    assert [scene["section_type"] for scene in sm] == ["location_scene", "location_scene"], sm
    harbor = next(scene for scene in sm if "HARBOR" in scene["sample_header"])
    warehouse = next(scene for scene in sm if "WAREHOUSE" in scene["sample_header"])
    assert len(harbor["source_blocks"]) == 2
    assert harbor["source_blocks"][0]["cue_prefix"].upper() == "INTERCUT WITH"
    assert warehouse["source_blocks"][0]["cue_prefix"].upper() == "FLASHBACK"
    assert warehouse["source_blocks"][0]["physical_header"].startswith("INT.")


def test_fact_validation_requires_contiguous_relation_and_checks_directions():
    source = "Mina reaches for the brass lever while Bo runs away."
    errors = m._fact_validation_errors(
        {"action": "Mina runs away", "shot_type": "wide", "camera_angle": "low_angle",
         "pace": "slow", "lighting_style": "neon", "director_notes": "dramatic"},
        source, source, "Phase 2",
    )
    fields = {error.split(" fact ", 1)[0].split()[-1] for error in errors}
    assert "action" in fields
    assert not ({"shot_type", "camera_angle", "pace", "lighting_style", "director_notes"} & fields)
    assert not m._fact_validation_errors(
        {"shot_type": "low angle", "camera_angle": "low angle", "pace": "slow",
         "lighting_style": "neon", "director_notes": "dramatic"},
        source, source, "Phase 2"
    )


def test_scene_box_place_may_name_a_fixture_the_shot_also_uses():
    from ai_film_editor_nodes.nodes.analyzer.scene_analyzer_node import AFE_SceneAnalyzer, validate_empty_scene_prompt
    place = "英国伦敦街角的一家小便利店，冷白灯管，货架靠墙，不打暗角。"
    assert validate_empty_scene_prompt(place, [], ["货架"]) == "contains screenplay fact: 货架"
    assert validate_empty_scene_prompt(place, [], ["货架"], place_text=place) == ""
    leaked = place + " 小宇把手机放在柜台上"
    assert "小宇把手机放在柜台上" in validate_empty_scene_prompt(
        leaked, [], ["货架", "小宇把手机放在柜台上"], place_text=place,
    )
    result = AFE_SceneAnalyzer.analyze_scenes(AFE_SceneAnalyzer, [{
        "shot_id": "shot_001", "scene_name": "店内（英国）", "scene_id": "scene_A",
        "scene_environment_en": place, "scene_box_environment": True,
        "environment_scope": "place_only", "environment_people": [], "environment_props": [],
        "character_names": ["小宇"], "props_list": ["货架"],
        "action": "小宇把手机放在柜台上",
    }])
    scenes = json.loads(result["result"][0])
    assert "货架" in scenes[0]["environment_prompt_en"]


def test_stringified_empty_place_only_lists_still_build_the_scene():
    from ai_film_editor_nodes.nodes.analyzer.scene_analyzer_node import AFE_SceneAnalyzer
    result = AFE_SceneAnalyzer.analyze_scenes(AFE_SceneAnalyzer, [{
        "shot_id": "shot_001", "scene_name": "Thai Beach Villa Terrace",
        "scene_id": "scene_terrace", "scene_name_en": "Thai Beach Villa Terrace",
        "scene_environment_en": "empty wooden terrace, white walls, ocean horizon, daylight",
        "environment": {
            "description": "empty wooden terrace, white walls, ocean horizon, daylight",
            "scope": "place_only", "people": "", "props": "",
            "location": "terrace", "time_of_day": "day", "weather": "",
            "lighting": "daylight", "color_temperature": "",
        },
        "character_names": ["Uncle"], "props_list": ["gold chain"],
        "action": "the printer feeds a receipt",
    }])
    scenes = json.loads(result["result"][0])
    assert scenes[0]["environment_people"] == []
    assert scenes[0]["environment_props"] == []
    assert "empty wooden terrace" in scenes[0]["environment_prompt_en"]


def test_named_place_only_people_still_block_the_scene():
    from ai_film_editor_nodes.nodes.analyzer.scene_analyzer_node import AFE_SceneAnalyzer
    try:
        AFE_SceneAnalyzer.analyze_scenes(AFE_SceneAnalyzer, [{
            "shot_id": "shot_001", "scene_name": "Terrace",
            "scene_environment_en": "empty wooden terrace",
            "environment": {"scope": "place_only", "people": ["Uncle"], "props": []},
        }])
    except ValueError as exc:
        assert "people and props" in str(exc)
    else:
        raise AssertionError("a named person must block place-only generation")


def test_place_only_requires_explicit_empty_people_and_props_arrays():
    from ai_film_editor_nodes.nodes.analyzer.scene_analyzer_node import AFE_SceneAnalyzer
    try:
        AFE_SceneAnalyzer.analyze_scenes(AFE_SceneAnalyzer, [{
            "shot_id": "shot_missing_env_sets", "scene_name": "Warehouse",
            "scene_environment_en": "empty warehouse, steel shelves",
            "environment_scope": "place_only", "environment_people": [],
        }])
    except ValueError as exc:
        assert "people and props" in str(exc)
    else:
        raise AssertionError("missing environment props must block place-only generation")


def test_prompt_lists_alternating_source_blocks_in_global_order():
    scene_map = [{"scene_index": 1, "scene_id": "scene_A", "sample_header": "A",
                  "preview": "A", "source_blocks": [
                      {"source_block_id": "block_001", "source_order": 0,
                       "scene_occurrence_id": "a1", "section_type": "location_scene",
                       "source_text": "A first."},
                      {"source_block_id": "block_003", "source_order": 2,
                       "scene_occurrence_id": "a2", "section_type": "location_scene",
                       "source_text": "A again."},
                  ]},
                 {"scene_index": 2, "scene_id": "scene_B", "sample_header": "B",
                  "preview": "B", "source_blocks": [{
                      "source_block_id": "block_002", "source_order": 1,
                      "scene_occurrence_id": "b1", "section_type": "location_scene",
                      "source_text": "B between."}]}]
    prompt = m._scene_map_to_prompt_text(scene_map)
    assert prompt.index("source_block_id=block_001") < prompt.index("source_block_id=block_002") < prompt.index("source_block_id=block_003")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for f in fns:
        f()
        print("PASS", f.__name__)
    print(f"{len(fns)}/{len(fns)} passed")

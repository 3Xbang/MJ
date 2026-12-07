"""A scene box that names places and their shots is the scene list."""
import json
import os

from ai_film_editor_nodes.nodes.director.scene_places import (
    assign_listed_places, listed_places, scene_records,
)

SAMPLE = """
三、场景
（一）三个场景
A 店内（英国），主场景。出现在 01 至 05、09、11 镜。冷白灯管。
B 海边露台（泰国）。出现在 06 至 08、10 镜。清晨自然光。
C 店门口。只出现在第 30 镜。街灯橙光。
"""


def test_lettered_paragraphs_are_places_and_prose_is_not():
    places = listed_places(SAMPLE)
    assert [item["name"] for item in places] == ["店内（英国）", "海边露台（泰国）", "店门口"]
    assert places[0]["shots"] == [1, 2, 3, 4, 5, 9, 11]
    assert places[1]["shots"] == [6, 7, 8, 10]
    assert places[2]["shots"] == [30]
    assert "出现在" not in places[0]["description"]
    assert "冷白灯管" in places[0]["description"]
    trailed = SAMPLE + "\n（二）三条硬规则\n光线替人物说话。店里的冷白是压力。\n"
    doorway = listed_places(trailed)[2]
    assert doorway["shots"] == [30]
    assert "街灯橙光" in doorway["description"]
    assert "人物" not in doorway["description"]
    wrapped = """
A 店内（英国）。出现在第 1 镜。冷白灯管。
货架靠墙。
B 海边露台（泰国）。出现在第 2 镜。清晨。
两个地方必须一眼分得开。
C 店门口。只出现在第 3 镜。街灯橙光。
（二）光线替人物说话。
"""
    places = listed_places(wrapped)
    assert [item["name"] for item in places] == ["店内（英国）", "海边露台（泰国）", "店门口"]
    assert places[0]["description"] == "店内（英国）。冷白灯管。"
    assert "货架" not in places[0]["description"]
    assert "人物" not in places[2]["description"]
    assert listed_places("他走进房间。A minute later。") == []
    assert listed_places("【场景 A：伦敦超市】\n甲站着。") == []


def test_named_shots_leave_the_single_unnamed_place():
    shots = [{"shot_id": f"shot_{n:03d}", "scene_id": "scene_001", "scene_name": "Unnamed Location"}
             for n in (1, 6, 30, 31)]
    places = listed_places(SAMPLE)
    assert assign_listed_places(shots, places) is True
    assert [shot["scene_name"] for shot in shots] == ["店内（英国）", "海边露台（泰国）", "店门口", "Unnamed Location"]
    assert shots[0]["scene_id"] == "scene_A"
    assert scene_records(places, shots)[2]["shot_appearances"] == ["shot_030"]
    assert assign_listed_places(shots, places) is False


def test_project_view_splits_a_collapsed_scene_list():
    import tempfile
    from ai_film_editor_nodes.nodes.director.customer_board import job_script
    from ai_film_editor_nodes.nodes.director.screenplay_source_units import film_shot_count
    from ai_film_editor_nodes.nodes.director.script_analysis_session import AnalysisSessionStore
    from ai_film_editor_nodes.webui.server import Api
    plot = "### 镜头 001（3 秒）\n甲。\n\n### 镜头 002（3 秒）\n乙。\n"
    scene = "A 店内。出现在第 1 镜。冷光。\n\nB 露台。出现在第 2 镜。晨光。"
    settings = {"script": plot, "script_scene": scene, "duration": 6, "seconds_per_shot": 5}
    script = job_script(settings)
    with tempfile.TemporaryDirectory() as root:
        api = Api(root, "http://127.0.0.1:8188")
        project = api.project_path("places")
        os.makedirs(project, exist_ok=True)
        store = AnalysisSessionStore(os.path.join(project, "analysis_session"), 1)
        session = store.create(script, film_shot_count(script, 6, 5), 5, [{"scene_id": "scene_001", "source_blocks": [{
            "source_block_id": "block_001", "source_text": script,
        }]}], cast=[])
        session["analysis_status"] = "complete"
        session["parsed_shots"] = [
            {"shot_id": "shot_001", "scene_id": "scene_001", "scene_name": "Unnamed Location",
             "scene_occurrence_id": "occurrence_001", "source_block_id": "block_001",
             "source_unit_ids": ["unit_001"], "section_type": "location_scene"},
            {"shot_id": "shot_002", "scene_id": "scene_001", "scene_name": "Unnamed Location",
             "scene_occurrence_id": "occurrence_001", "source_block_id": "block_001",
             "source_unit_ids": ["unit_002"], "section_type": "location_scene"},
        ]
        store.save(session)
        analysis = {
            "schema_version": "afe-analysis-v1", "analysis_status": "complete",
            "expected_shot_count": 2, "session_signature": session["script_signature"],
            "source_manifest": [{"order": 0, "source_block_id": "block_001",
                                 "unit_ids": ["unit_001", "unit_002"]}],
            "shots": session["parsed_shots"],
            "cast": [{"name": "甲"}],
        }
        with open(os.path.join(project, "analysis.json"), "w", encoding="utf-8") as fh:
            json.dump(analysis, fh)
        with open(os.path.join(project, "ui_state.json"), "w", encoding="utf-8") as fh:
            json.dump({"settings": settings, "scenes": [{"scene_name": "Unnamed Location"}]}, fh)
        view = api.project_view("places")
        assert [item["scene_name"] for item in view["analysis"]["scenes"]] == ["店内", "露台"]
        assert [shot["scene"] for shot in view["analysis"]["shots"]] == ["店内", "露台"]

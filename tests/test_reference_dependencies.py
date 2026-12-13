"""CPU reference identity and scoped dependency regressions."""
import json
import os
import sys
import tempfile
from unittest.mock import patch

import torch
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(ROOT))
from ai_film_editor_nodes.nodes.video.shot_prompt_contract import dependencies_for_shot
from ai_film_editor_nodes.nodes.video.shot_keyframe_node import pick_scene_image
from ai_film_editor_nodes.nodes.video import shot_keyframe_node, wan_shot_renderer_node
from ai_film_editor_nodes.nodes.analyzer import scene_image_generator_node, props_image_generator_node
from ai_film_editor_nodes.nodes.video import cast_ref_generator_node
from ai_film_editor_nodes.nodes.video import movie_assembler_node
from ai_film_editor_nodes.nodes.video._common import save_png


def test_dependency_scope_is_entity_specific():
    a = dependencies_for_shot({"shot_id": "shot_1", "scene_id": "scene_a", "character_names": ["Mina"], "props_list": ["key"]})
    b = dependencies_for_shot({"shot_id": "shot_2", "scene_id": "scene_b", "character_names": ["Bo"], "props_list": []})
    assert a["scene"] == ["scene_a"] and b["scene"] == ["scene_b"]
    assert a["characters"] == ["Mina"] and b["characters"] == ["Bo"]
    assert a["props"] == ["key"] and b["props"] == []
    assert set(a["characters"]).isdisjoint(b["characters"])


def test_reference_slot_identity_does_not_use_a_different_scene_or_person():
    # The keyframe node's stable contract is intentionally represented as IDs, not positions.
    shot = {"shot_id": "shot_3", "scene_id": "scene_custom", "character_names": ["OnlyPerson"], "props_list": ["OnlyProp"]}
    deps = dependencies_for_shot(shot)
    assert deps == {"scene": ["scene_custom"], "characters": ["OnlyPerson"],
                    "props": ["OnlyProp"], "shot": ["shot_3"]}


import tempfile

from ai_film_editor_nodes.nodes.video.movie_assembler_node import AFE_MovieAssembler


def test_assembler_does_not_hide_unskipped_missing_clip():
    with tempfile.TemporaryDirectory() as project:
        try:
            AFE_MovieAssembler().assemble(
                [{"shot_id": "shot_001"}, {"shot_id": "shot_002"}],
                project, skip_shots="shot_001", approved=True,
            )
        except RuntimeError as exc:
            assert "shot_002" in str(exc)
            assert "unskipped" in str(exc)
        else:
            raise AssertionError("missing unskipped clip was silently accepted")


def test_keyframe_rejects_missing_scene_identity_instead_of_using_scene_one():
    views = [torch.zeros(1, 8, 8, 3), None, None]
    try:
        pick_scene_image(views, {"shot_id": "shot_007", "scene_id": "scene_missing"},
                         ["displayed_scene"], {})
    except ValueError as exc:
        assert "No matching scene reference" in str(exc)
    else:
        raise AssertionError("missing scene identity silently selected another scene")


def test_keyframe_all_generation_failures_are_reported_and_blocked():
    shot = {"shot_id": "shot_001", "scene_id": "scene_001", "scene_name": "Scene",
            "character_names": [], "props_list": [], "duration_seconds": 5}
    with tempfile.TemporaryDirectory() as project:
        scene = torch.zeros(1, 8, 8, 3)
        with patch.object(shot_keyframe_node, "project_dir", return_value=project), \
             patch.object(shot_keyframe_node, "_load_models", return_value=(object(), object(), object())), \
             patch.object(shot_keyframe_node, "get_node", return_value=object()), \
             patch.object(shot_keyframe_node, "call", return_value=[object()]), \
             patch.object(shot_keyframe_node, "_generate_frame", side_effect=RuntimeError("mock qwen failure")):
            try:
                shot_keyframe_node.AFE_ShotKeyframeGenerator().generate(
                    [shot], [], scene, torch.zeros(0, 8, 8, 3), "project", "style",
                    approved=True, auto_all=False)
            except RuntimeError as exc:
                assert "shot_001" in str(exc)
                assert "blocked" in str(exc)
            else:
                raise AssertionError("all failed keyframes were reported as successful")


def test_a_prop_note_edits_the_uploaded_reference_and_keeps_the_object():
    source = torch.zeros(1, 8, 8, 3)
    seen = []
    with tempfile.TemporaryDirectory() as project:
        with patch.object(props_image_generator_node, "project_dir", return_value=project), \
             patch.object(props_image_generator_node.user_refs, "load_user_ref", return_value=source), \
             patch.object(props_image_generator_node.user_refs, "qwen_variant",
                          side_effect=lambda image, prompt, seed: seen.append(prompt) or image):
            result = props_image_generator_node.AFE_PropsImageGenerator().generate(
                "", props_json=json.dumps([{"name": "佛珠", "ai_prompt": "brown prayer beads"}]),
                size=8, steps=4, approved=True, project_name="project",
                revision_notes="佛珠: 深褐色圆形，108颗，串成一圈",
                redo_props="佛珠:1")
    assert seen and "[Image_1]" in seen[0] and "108颗" in seen[0]
    manifest = json.loads(result["ui"]["afe_manifest"][0])
    assert manifest[0]["source"] == "edited"


def test_an_uploaded_prop_without_a_note_stays_the_picture():
    source = torch.ones(1, 8, 8, 3)
    with tempfile.TemporaryDirectory() as project:
        with patch.object(props_image_generator_node, "project_dir", return_value=project), \
             patch.object(props_image_generator_node.user_refs, "load_user_ref", return_value=source), \
             patch.object(props_image_generator_node.user_refs, "qwen_variant",
                          side_effect=AssertionError("a note-free reference must not be redrawn")):
            result = props_image_generator_node.AFE_PropsImageGenerator().generate(
                "", props_json=json.dumps([{"name": "佛珠", "ai_prompt": "brown prayer beads"}]),
                size=8, steps=4, approved=True, project_name="project")
    manifest = json.loads(result["ui"]["afe_manifest"][0])
    assert manifest[0]["source"] == "uploaded"


def test_a_prop_note_without_a_photo_keeps_the_original_description():
    prompt = props_image_generator_node.prop_text_prompt("佛珠", "brown prayer beads", "深褐色圆形，108颗")
    assert "brown prayer beads" in prompt and "108颗" in prompt
    plain = props_image_generator_node.prop_text_prompt("佛珠", "brown prayer beads", "")
    assert plain.startswith("Product photography, pure white studio background, clean isolated brown prayer beads,")
    assert "correction" not in plain


def test_uploaded_scene_reference_is_processed_as_an_empty_scene_for_every_view():
    source = torch.zeros(1, 8, 8, 3)
    edit_prompts = []
    with tempfile.TemporaryDirectory() as project:
        with patch.object(scene_image_generator_node, "project_dir", return_value=project), \
             patch.object(scene_image_generator_node, "gate_is_open", return_value=True), \
             patch.object(scene_image_generator_node.user_refs, "load_user_ref", return_value=source), \
             patch.object(scene_image_generator_node.user_refs, "qwen_variant",
                          side_effect=lambda image, prompt, seed: edit_prompts.append(prompt) or image):
            result = scene_image_generator_node.AFE_SceneImageGenerator().generate(
                "", scenes_json=json.dumps([{"scene_id": "scene_001", "name": "Room"}]),
                width=8, height=8, steps=8, approved=True, project_name="project")
    assert len(edit_prompts) == 3
    assert all("Remove every person" in prompt and "EMPTY set" in prompt for prompt in edit_prompts)
    assert edit_prompts[0].startswith("Wide front view")
    assert edit_prompts[1].startswith("Side view")
    assert edit_prompts[2].startswith("Close-up")
    manifest = json.loads(result["ui"]["afe_manifest"][0])
    assert len(manifest) == 3 and all(item["source"] == "uploaded" for item in manifest)


def test_wan_failure_invalidates_existing_clip_and_blocks_completion():
    with tempfile.TemporaryDirectory() as project:
        os.makedirs(os.path.join(project, "keyframes"), exist_ok=True)
        os.makedirs(os.path.join(project, "clips"), exist_ok=True)
        os.makedirs(os.path.join(project, "clips_av"), exist_ok=True)
        save_png(torch.zeros(1, 8, 8, 3), os.path.join(project, "keyframes", "shot_001.png"))
        for path in (os.path.join(project, "clips", "shot_001.mp4"),
                     os.path.join(project, "clips", "shot_001.json"),
                     os.path.join(project, "clips_av", "shot_001.mp4")):
            open(path, "wb").write(b"stale")
        shot = {"shot_id": "shot_001", "scene_id": "scene_001", "character_names": [],
                "props_list": [], "action": "waits", "duration_seconds": 1}
        with patch.object(wan_shot_renderer_node, "_load_wan", return_value=object()), \
             patch.object(wan_shot_renderer_node, "render_shot", side_effect=RuntimeError("mock wan failure")):
            try:
                wan_shot_renderer_node.AFE_WanShotRenderer().render(
                    [shot], project, "style", max_shots=1, approved=True, auto_all=False)
            except RuntimeError as exc:
                assert "blocked" in str(exc) and "shot_001" in str(exc)
            else:
                raise AssertionError("Wan failure was reported as a completed render")
        assert not os.path.exists(os.path.join(project, "clips", "shot_001.mp4"))
        assert not os.path.exists(os.path.join(project, "clips", "shot_001.json"))
        assert not os.path.exists(os.path.join(project, "clips_av", "shot_001.mp4"))




def _write_current_clip_metadata(project, shot, sid="shot_001", render_sig="render-v1"):
    os.makedirs(os.path.join(project, "keyframes"), exist_ok=True)
    os.makedirs(os.path.join(project, "clips"), exist_ok=True)
    save_png(torch.zeros(1, 8, 8, 3), os.path.join(project, "keyframes", f"{sid}.png"))
    shot = dict(shot, shot_id=sid)
    key_hash = movie_assembler_node._keyframe_hash(
        os.path.join(project, "keyframes", f"{sid}.png"))
    metadata = {"sig": render_sig, "keyframe_sig": key_hash,
                "contract_sig": movie_assembler_node.md5(
                    movie_assembler_node.render_shared_facts(shot), False),
                "shot_id": sid}
    open(os.path.join(project, "clips", f"{sid}.mp4"), "wb").write(b"silent")
    with open(os.path.join(project, "clips", f"{sid}.json"), "w", encoding="utf-8") as handle:
        json.dump(metadata, handle)
    return shot, metadata


def test_assembler_accepts_the_continuity_sentence_stored_on_the_clip():
    from ai_film_editor_nodes.nodes.video.shot_continuity import finalize_render_prompt, link_shots
    shot = {
        "shot_id": "shot_001", "scene_id": "scene_001", "character_names": [],
        "props_list": [], "action": "waits", "duration_seconds": 1,
        "source_shot_text": "- 地点：纯黑背景\n- 入画：双手\n- 镜头：手部特写\n- 运镜：固定\n- 动作开始：捏住佛珠",
    }
    linked = link_shots([shot])[0]
    style = "3D cartoon"
    with tempfile.TemporaryDirectory() as project, patch.object(movie_assembler_node, "concat_mp4"):
        written, metadata = _write_current_clip_metadata(project, linked)
        prompt = finalize_render_prompt(
            movie_assembler_node.build_video_prompt(written, style, False), written, "keyframe", "")
        metadata["prompt_sig"] = movie_assembler_node.md5(prompt)
        with open(os.path.join(project, "clips", "shot_001.json"), "w", encoding="utf-8") as handle:
            json.dump(metadata, handle)
        movie_assembler_node.AFE_MovieAssembler().assemble([shot], project, render_style=style, approved=True)


def test_assembler_rejects_a_clip_that_omits_the_continuity_sentence():
    from ai_film_editor_nodes.nodes.video.shot_continuity import link_shots
    shot = {
        "shot_id": "shot_001", "scene_id": "scene_001", "character_names": [],
        "props_list": [], "action": "waits", "duration_seconds": 1,
        "source_shot_text": "- 地点：纯黑背景\n- 入画：双手\n- 镜头：手部特写\n- 运镜：固定\n- 动作开始：捏住佛珠",
    }
    linked = link_shots([shot])[0]
    style = "3D cartoon"
    with tempfile.TemporaryDirectory() as project, patch.object(movie_assembler_node, "concat_mp4"):
        written, metadata = _write_current_clip_metadata(project, linked)
        metadata["prompt_sig"] = movie_assembler_node.md5(
            movie_assembler_node.build_video_prompt(written, style, False))
        with open(os.path.join(project, "clips", "shot_001.json"), "w", encoding="utf-8") as handle:
            json.dump(metadata, handle)
        try:
            movie_assembler_node.AFE_MovieAssembler().assemble([shot], project, render_style=style, approved=True)
        except RuntimeError as exc:
            assert "clip prompt signature is stale" in str(exc)
        else:
            raise AssertionError("a clip without the continuity sentence was assembled")


def test_assembler_accepts_a_current_audio_copy_with_source_and_audio_signatures():
    shot = {"shot_id": "shot_001", "scene_id": "scene_001", "character_names": [],
            "props_list": [], "action": "waits", "duration_seconds": 1}
    with tempfile.TemporaryDirectory() as project, patch.object(movie_assembler_node, "concat_mp4") as concat:
        shot, metadata = _write_current_clip_metadata(project, shot)
        os.makedirs(os.path.join(project, "clips_av"), exist_ok=True)
        open(os.path.join(project, "clips_av", "shot_001.mp4"), "wb").write(b"audio")
        with open(os.path.join(project, "clips_av", "shot_001.json"), "w", encoding="utf-8") as handle:
            json.dump(dict(metadata, source_render_sig="render-v1", audio_sig="audio-v1"), handle)
        result = movie_assembler_node.AFE_MovieAssembler().assemble(
            [shot], project, audio_manifest=json.dumps({"shot_001": {"audio_sig": "audio-v1"}}), approved=True)
        assert result["result"][0].endswith("final_movie.mp4")
        assert concat.call_args.args[0][0].endswith(os.path.join("clips_av", "shot_001.mp4"))


def test_audio_copy_without_current_manifest_falls_back_to_silent_clip():
    shot = {"shot_id": "shot_001", "scene_id": "scene_001", "character_names": [],
            "props_list": [], "action": "waits", "duration_seconds": 1}
    with tempfile.TemporaryDirectory() as project, patch.object(movie_assembler_node, "concat_mp4") as concat:
        shot, metadata = _write_current_clip_metadata(project, shot)
        os.makedirs(os.path.join(project, "clips_av"), exist_ok=True)
        open(os.path.join(project, "clips_av", "shot_001.mp4"), "wb").write(b"audio")
        with open(os.path.join(project, "clips_av", "shot_001.json"), "w", encoding="utf-8") as handle:
            json.dump(dict(metadata, source_render_sig="render-v1", audio_sig="audio-v1"), handle)
        movie_assembler_node.AFE_MovieAssembler().assemble([shot], project, approved=True)
        assert concat.call_args.args[0][0].endswith(os.path.join("clips", "shot_001.mp4"))


def test_stale_audio_copy_does_not_mask_a_current_silent_clip():
    shot = {"shot_id": "shot_001", "scene_id": "scene_001", "character_names": [],
            "props_list": [], "action": "waits", "duration_seconds": 1}
    with tempfile.TemporaryDirectory() as project, patch.object(movie_assembler_node, "concat_mp4") as concat:
        shot, metadata = _write_current_clip_metadata(project, shot)
        os.makedirs(os.path.join(project, "clips_av"), exist_ok=True)
        open(os.path.join(project, "clips_av", "shot_001.mp4"), "wb").write(b"old audio")
        with open(os.path.join(project, "clips_av", "shot_001.json"), "w", encoding="utf-8") as handle:
            json.dump(dict(metadata, source_render_sig="old-render", audio_sig="audio-v1"), handle)
        movie_assembler_node.AFE_MovieAssembler().assemble([shot], project, approved=True)
        assert concat.call_args.args[0][0].endswith(os.path.join("clips", "shot_001.mp4"))


def test_audio_manifest_signature_change_rejects_old_audio_copy():
    shot = {"shot_id": "shot_001", "scene_id": "scene_001", "character_names": [],
            "props_list": [], "action": "waits", "duration_seconds": 1}
    with tempfile.TemporaryDirectory() as project, patch.object(movie_assembler_node, "concat_mp4") as concat:
        shot, metadata = _write_current_clip_metadata(project, shot)
        os.makedirs(os.path.join(project, "clips_av"), exist_ok=True)
        open(os.path.join(project, "clips_av", "shot_001.mp4"), "wb").write(b"old audio")
        with open(os.path.join(project, "clips_av", "shot_001.json"), "w", encoding="utf-8") as handle:
            json.dump(dict(metadata, source_render_sig="render-v1", audio_sig="old-audio"), handle)
        audio_path = os.path.join(project, "new_dialogue.wav")
        open(audio_path, "wb").write(b"new audio")
        manifest = json.dumps({"shot_001": {"audio_path": audio_path}})
        movie_assembler_node.AFE_MovieAssembler().assemble(
            [shot], project, audio_manifest=manifest, approved=True)
        assert concat.call_args.args[0][0].endswith(os.path.join("clips", "shot_001.mp4"))


def test_wan_model_load_failure_invalidates_audio_copy_without_silent_clip():
    with tempfile.TemporaryDirectory() as project:
        os.makedirs(os.path.join(project, "keyframes"), exist_ok=True)
        os.makedirs(os.path.join(project, "clips_av"), exist_ok=True)
        save_png(torch.zeros(1, 8, 8, 3), os.path.join(project, "keyframes", "shot_001.png"))
        open(os.path.join(project, "clips_av", "shot_001.mp4"), "wb").write(b"old audio")
        shot = {"shot_id": "shot_001", "scene_id": "scene_001", "character_names": [],
                "props_list": [], "action": "waits", "duration_seconds": 1}
        with patch.object(wan_shot_renderer_node, "_load_wan", side_effect=RuntimeError("model unavailable")):
            try:
                wan_shot_renderer_node.AFE_WanShotRenderer().render(
                    [shot], project, "style", max_shots=1, approved=True, auto_all=False)
            except RuntimeError as exc:
                assert "shot_001" in str(exc) and "blocked" in str(exc)
            else:
                raise AssertionError("Wan model failure was not reported")
        assert not os.path.exists(os.path.join(project, "clips_av", "shot_001.mp4"))


def test_empty_cast_and_props_are_valid_no_reference_paths():
    cast_result = cast_ref_generator_node.AFE_CastRefGenerator().generate(
        [], "style", approved=True, project_name="empty_cast")
    assert cast_result["result"][0].shape[0] == 0
    props_result = props_image_generator_node.AFE_PropsImageGenerator().generate(
        "", props_json="[]", approved=True, project_name="empty_props")
    assert props_result["result"][0].shape[0] == 0
    assert json.loads(props_result["result"][2]) == []


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)

"""H3 director timeline and the /afe/ video step that runs it."""
import os
import tempfile

import torch

from ai_film_editor_nodes import NODE_CLASS_MAPPINGS
from ai_film_editor_nodes.nodes.video._common import save_png
from ai_film_editor_nodes.nodes.video.h3_director import h3_canvas, plan_segments, segment_plan, steps_for
from ai_film_editor_nodes.nodes.video.h3_shot_renderer_node import (
    PREVIOUS_SHOT_SUFFIX, AFE_H3Director, _as_audio, _as_frames,
)
from ai_film_editor_nodes.webui.graphs import build_prompt, validate_prompt


def test_portrait_requests_share_the_h3_canvas():
    assert h3_canvas(480, 832) == (768, 1344)
    assert h3_canvas(720, 1280) == (768, 1344)


def test_frame_plan_stays_on_the_model_grid():
    assert plan_segments(5) == [124]
    assert plan_segments(15) == [362]
    long = plan_segments(20)
    assert long[0] == 362
    assert all(n % 17 == 5 and n <= 362 for n in long)
    assert sum(long) - (len(long) - 1) >= round(20 * 24) - 4


def test_continued_shot_opens_on_the_previous_tail():
    rows = segment_plan(5, "tail")
    assert rows[0]["task"] == "fl2v"
    assert rows[0]["opening"] == "tail"
    carry = segment_plan(20, "keyframe")
    assert carry[0]["opening"] == "keyframe"
    assert carry[1]["opening"] == "carry"
    assert steps_for(True) == 8
    assert steps_for(False) == 20


def test_audio_and_frames_keep_time_major_layout():
    frames = _as_frames(torch.zeros(1, 4, 8, 8, 3))
    assert frames.shape == (4, 8, 8, 3)
    wave, rate = _as_audio({"waveform": torch.zeros(1, 2, 80), "sample_rate": 32000})
    assert wave.shape == (80, 2)
    assert rate == 32000
    time_major, _ = _as_audio(torch.zeros(1, 80, 2))
    assert time_major.shape == (80, 2)


def test_same_camera_video_starts_from_the_previous_last_frame():
    seen = []

    def fake_render(models, image, prompt, *args, **kwargs):
        seen.append((round(float(image.mean()), 2), prompt))
        return torch.ones(4, 8, 8, 3)

    shots = [
        {"shot_id": "shot_001", "duration_seconds": 1,
         "source_shot_text": "地点：藤椅。\n入画：胖叔胸口以上。\n镜头：胸口以上。"},
        {"shot_id": "shot_002", "duration_seconds": 1,
         "source_shot_text": "地点：藤椅。\n入画：胖叔胸口以上。\n镜头：胸口以上。"},
    ]
    with tempfile.TemporaryDirectory() as project:
        os.makedirs(os.path.join(project, "keyframes"))
        save_png(torch.zeros(1, 8, 8, 3), os.path.join(project, "keyframes", "shot_001.png"))
        save_png(torch.zeros(1, 8, 8, 3), os.path.join(project, "keyframes", "shot_002.png"))
        from unittest.mock import patch
        with patch("ai_film_editor_nodes.nodes.video.h3_shot_renderer_node._load_h3", return_value=object()), \
             patch("ai_film_editor_nodes.nodes.video.h3_shot_renderer_node.write_mp4"), \
             patch("ai_film_editor_nodes.nodes.video.h3_shot_renderer_node.render_shot", side_effect=fake_render):
            result = AFE_H3Director().render([dict(s) for s in shots], project, "style", approved=True)
    assert seen[0][0] == 0.0
    assert PREVIOUS_SHOT_SUFFIX not in seen[0][1]
    assert seen[1][0] == 1.0
    assert PREVIOUS_SHOT_SUFFIX in seen[1][1]
    assert "shot_001→shot_002" in result["result"][1]
    assert "H3 导演台" in result["result"][1]


def test_stage_four_uses_the_director():
    prompt, labels = build_prompt(4, "afe_project", {"script": "x"}, os.path.join(tempfile.gettempdir(), "afe"))
    assert prompt["12"]["class_type"] == "AFE_H3Director"
    assert "导演台" in labels["12"]
    assert validate_prompt(prompt, NODE_CLASS_MAPPINGS) == []

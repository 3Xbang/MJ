"""Seedream / Seedance request shape. No network."""
import base64
import os
import tempfile

import torch

from ai_film_editor_nodes.nodes.video import ark_media, wan_shot_renderer_node
from ai_film_editor_nodes.nodes.video._common import save_png


def test_sizes_and_duration_follow_the_film_frame():
    assert ark_media.pixel_size(1024, 576) == "2816x1584"
    assert ark_media.pixel_size(768, 1152) == "1776x2368"
    assert ark_media.pixel_size(1024, 1024) == "2048x2048"
    assert ark_media.seedance_seconds(2) == 4
    assert ark_media.seedance_seconds(3) == 4
    assert ark_media.seedance_seconds(6) == 6
    assert ark_media.seedance_seconds(40) == 30
    assert ark_media.video_resolution(832) == "720p"
    assert ark_media.video_resolution(1024) == "1080p"


def test_seedream_request_names_references_and_turns_watermark_off(monkeypatch):
    seen = {}

    def fake_request(method, path, payload, timeout):
        seen["path"] = path
        seen["payload"] = payload
        png = ark_media._png_bytes(torch.zeros(1, 8, 8, 3))
        return {"data": [{"b64_json": base64.b64encode(png).decode("ascii")}]}

    monkeypatch.setenv("ARK_API_KEY", "test-key")
    monkeypatch.setattr(ark_media, "_request", fake_request)
    image = ark_media.generate_image(
        "keep [Image_1] and [Image_2]", width=1024, height=576,
        references=[torch.zeros(1, 4, 4, 3), torch.ones(1, 4, 4, 3)])
    assert image.shape[0] == 1
    body = seen["payload"]
    assert seen["path"] == "/images/generations"
    assert body["model"] == ark_media.IMAGE_MODEL
    assert body["watermark"] is False
    assert body["size"] == "2816x1584"
    assert "参考图1" in body["prompt"] and "参考图2" in body["prompt"]
    assert isinstance(body["image"], list) and len(body["image"]) == 2


def test_seedance_request_is_silent_and_trims_a_short_shot(monkeypatch):
    calls = []

    def fake_request(method, path, payload, timeout):
        calls.append((method, path, payload))
        if method == "POST":
            return {"id": "task-1"}
        return {"status": "succeeded", "content": {"video_url": "https://example.invalid/clip.mp4"}}

    monkeypatch.setenv("ARK_API_KEY", "test-key")
    monkeypatch.setattr(ark_media, "_request", fake_request)
    monkeypatch.setattr(ark_media, "_download", lambda url: b"full-mp4")
    monkeypatch.setattr(ark_media, "trim_mp4", lambda data, seconds: f"trimmed-{seconds}".encode())
    monkeypatch.setattr(ark_media.time, "sleep", lambda _n: None)
    mp4 = ark_media.generate_video(torch.zeros(1, 8, 8, 3), "hands stay in frame", 3, 832)
    assert mp4 == b"trimmed-3.0"
    body = calls[0][2]
    assert body["model"] == ark_media.VIDEO_MODEL
    assert body["duration"] == 4
    assert body["generate_audio"] is False
    assert body["watermark"] is False
    assert body["ratio"] == "adaptive"
    assert body["resolution"] == "720p"
    assert body["content"][1]["role"] == "first_frame"


def test_renderer_writes_seedance_bytes_and_keeps_the_tail(monkeypatch):
    with tempfile.TemporaryDirectory() as project:
        os.makedirs(os.path.join(project, "keyframes"))
        save_png(torch.zeros(1, 8, 8, 3), os.path.join(project, "keyframes", "shot_001.png"))
        monkeypatch.setattr(wan_shot_renderer_node, "_load_wan", lambda fast: object())
        monkeypatch.setattr(wan_shot_renderer_node, "render_shot", lambda *args, **kwargs: b"seedance-mp4")

        def fake_tail(mp4_path, png_path):
            save_png(torch.ones(1, 8, 8, 3), png_path)
            return True

        monkeypatch.setattr(wan_shot_renderer_node, "extract_last_frame", fake_tail)
        shot = {"shot_id": "shot_001", "scene_id": "scene_001", "character_names": [],
                "props_list": [], "action": "waits", "duration_seconds": 3}
        result = wan_shot_renderer_node.AFE_WanShotRenderer().render(
            [shot], project, "style", max_shots=1, approved=True, auto_all=False)
        assert "Seedance 2.5" in result["result"][1]
        with open(os.path.join(project, "clips", "shot_001.mp4"), "rb") as handle:
            assert handle.read() == b"seedance-mp4"
        assert os.path.exists(os.path.join(project, "clips", "shot_001_tail.png"))


def test_missing_api_key_is_reported_in_chinese(monkeypatch):
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    try:
        ark_media.require_api_key()
    except RuntimeError as exc:
        assert "ARK_API_KEY" in str(exc)
    else:
        raise AssertionError("missing key was accepted")

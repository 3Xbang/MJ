"""Volcengine Ark client for the film's pictures and shots.

Pictures: Seedream 5.0 Pro (`doubao-seedream-5-0-pro-260628`).
Shots: Seedance 2.5 (`doubao-seedance-2-5-260628`), one clip per shot.

The key is read from the environment variable ARK_API_KEY. It is never stored
in the project settings.
"""
from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

import numpy as np
import torch

IMAGE_MODEL = "doubao-seedream-5-0-pro-260628"
VIDEO_MODEL = "doubao-seedance-2-5-260628"
_BASE = "https://ark.cn-beijing.volces.com/api/v3"


def require_api_key() -> str:
    key = os.environ.get("ARK_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "没有配置火山方舟 API Key。在这台机器上执行 export ARK_API_KEY=你的密钥，"
            "并写入 ~/.bashrc，然后重启工坊，再生成图片或视频。"
        )
    return key


def pixel_size(width: int, height: int) -> str:
    """Seedream 5.0 Pro 2K pixel size for the frame's aspect."""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        return "2816x1584"
    ratio = w / h
    if ratio >= 1.5:
        return "2816x1584"
    if ratio <= 0.75:
        return "1776x2368"
    return "2048x2048"


def seedance_seconds(duration: float) -> int:
    """Seedance accepts an integer from 4 to 30 seconds."""
    try:
        seconds = int(round(float(duration)))
    except (TypeError, ValueError):
        seconds = 5
    return max(4, min(30, seconds))


def video_resolution(width: int) -> str:
    return "1080p" if int(width) >= 1000 else "720p"


def _prompt_for_seedream(prompt: str) -> str:
    text = prompt or ""
    for i in range(1, 11):
        text = text.replace(f"[Image_{i}]", f"参考图{i}")
    return text


def _png_bytes(image: torch.Tensor) -> bytes:
    from PIL import Image
    arr = image[0] if image.dim() == 4 else image
    arr = (arr.clamp(0, 1).detach().cpu().numpy() * 255.0).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr[:, :, :3]).save(buf, format="PNG")
    return buf.getvalue()


def _tensor_from_bytes(data: bytes) -> torch.Tensor:
    from PIL import Image
    img = Image.open(io.BytesIO(data)).convert("RGB")
    arr = np.asarray(img).astype(np.float32) / 255.0
    return torch.from_numpy(arr).unsqueeze(0)


def _data_url(image: torch.Tensor) -> str:
    return "data:image/png;base64," + base64.b64encode(_png_bytes(image)).decode("ascii")


def _request(method: str, path: str, payload: dict | None, timeout: int) -> dict:
    url = os.environ.get("ARK_BASE_URL", _BASE).rstrip("/") + path
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", "Bearer " + require_api_key())
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:800]
        raise RuntimeError(f"火山方舟接口失败（{exc.code}）：{detail}") from None


def _download(url: str) -> bytes:
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=180) as resp:
        return resp.read()


def generate_image(prompt: str, *, width: int, height: int,
                   references: list | None = None) -> torch.Tensor:
    """One Seedream 5.0 Pro picture. references are tensors, up to 10."""
    refs = [ref for ref in (references or []) if ref is not None][:10]
    images = [_data_url(ref) for ref in refs]
    body = {
        "model": os.environ.get("ARK_IMAGE_MODEL", IMAGE_MODEL),
        "prompt": _prompt_for_seedream(prompt),
        "size": pixel_size(width, height),
        "output_format": "png",
        "response_format": "b64_json",
        "watermark": False,
    }
    if len(images) == 1:
        body["image"] = images[0]
    elif images:
        body["image"] = images
    result = _request("POST", "/images/generations", body, timeout=180)
    data = (result.get("data") or [{}])[0]
    if data.get("b64_json"):
        raw = base64.b64decode(data["b64_json"])
    elif data.get("url"):
        raw = _download(data["url"])
    else:
        raise RuntimeError("Seedream 没有返回图片")
    return _tensor_from_bytes(raw)


def _video_url(task: dict) -> str:
    content = task.get("content") or task.get("output") or {}
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            url = item.get("video_url") or item.get("url")
            if isinstance(url, dict):
                url = url.get("url")
            if url:
                return str(url)
        content = {}
    url = content.get("video_url") if isinstance(content, dict) else None
    if isinstance(url, dict):
        url = url.get("url")
    if not url:
        raise RuntimeError("Seedance 完成了，但没有视频地址")
    return str(url)


def trim_mp4(data: bytes, seconds: float) -> bytes:
    """Cut a clip back to the screenplay duration. The opening frame stays."""
    from ai_film_editor_nodes.nodes.video._common import ffmpeg_exe
    src = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
    dst = src.name + ".trim.mp4"
    try:
        src.write(data)
        src.close()
        cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", "-i", src.name,
               "-t", f"{float(seconds):.3f}", "-an",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "17", dst]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0 or not os.path.exists(dst):
            detail = proc.stderr.decode("utf-8", "replace")[:300]
            raise RuntimeError("裁回剧本时长失败：" + detail)
        with open(dst, "rb") as handle:
            return handle.read()
    finally:
        for path in (src.name, dst):
            try:
                os.remove(path)
            except OSError:
                pass


def generate_video(image: torch.Tensor, prompt: str, duration: float, width: int) -> bytes:
    """One Seedance 2.5 clip from the opening frame. Shorter than 4s is trimmed back."""
    seconds = seedance_seconds(duration)
    body = {
        "model": os.environ.get("ARK_VIDEO_MODEL", VIDEO_MODEL),
        "content": [
            {"type": "text", "text": prompt or ""},
            {"type": "image_url", "image_url": {"url": _data_url(image)}, "role": "first_frame"},
        ],
        "ratio": "adaptive",
        "duration": seconds,
        "resolution": video_resolution(width),
        "generate_audio": False,
        "watermark": False,
        "return_last_frame": False,
    }
    created = _request("POST", "/contents/generations/tasks", body, timeout=60)
    task_id = created.get("id") or created.get("task_id")
    if not task_id:
        raise RuntimeError("Seedance 没有返回任务编号")
    deadline = time.time() + 20 * 60
    while time.time() < deadline:
        time.sleep(5)
        task = _request("GET", f"/contents/generations/tasks/{task_id}", None, timeout=60)
        status = str(task.get("status") or "").lower()
        if status in ("succeeded", "success"):
            mp4 = _download(_video_url(task))
            if float(duration) + 0.05 < seconds:
                mp4 = trim_mp4(mp4, float(duration))
            return mp4
        if status in ("failed", "cancelled", "canceled", "expired"):
            raise RuntimeError(f"Seedance 生成失败：{task.get('error') or task}")
    raise RuntimeError("Seedance 超时，这个镜头没有在 20 分钟内完成")

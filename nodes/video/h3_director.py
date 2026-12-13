"""H3 director timeline for one film.

Pure planning: no ComfyUI and no weights. The renderer turns each row into one
MiniMax H3 first/last-frame sample (fl2v). A continued shot opens on the previous
shot's last frame. A shot longer than the model's trained length is several rows,
and every row after the first opens on the previous row's last frame.
"""
from __future__ import annotations

import math

FPS = 24
# Trained length is about 124–362 frames (17k+5). 362 is the longest single sample.
MAX_FRAMES = 17 * 21 + 5
CANVAS_MULTIPLE = 32
BASE_SHORT_EDGE = 768
MAX_PIXELS = 768 * 1344


def align_frame_count(n: int) -> int:
    """Snap a frame count up onto H3's 17k+5 grid."""
    n = max(5, int(n))
    while n % 17 != 5:
        n += 1
    return n


def h3_canvas(width: int, height: int) -> tuple[int, int]:
    """Legal H3 canvas: 768 short edge, area capped at 768×1344, both axes multiples of 32.

    480×832 and 720×1280 are both 9:16 requests. Both land on the portrait canvas.
    """
    width = max(1, int(width))
    height = max(1, int(height))
    ratio = width / height
    if ratio >= 1.0:
        nom_w, nom_h = BASE_SHORT_EDGE * ratio, float(BASE_SHORT_EDGE)
    else:
        nom_w, nom_h = float(BASE_SHORT_EDGE), BASE_SHORT_EDGE / ratio
    if nom_w * nom_h > MAX_PIXELS:
        scale = math.sqrt(MAX_PIXELS / (nom_w * nom_h))
        nom_w, nom_h = nom_w * scale, nom_h * scale
    return (
        max(CANVAS_MULTIPLE, round(nom_w / CANVAS_MULTIPLE) * CANVAS_MULTIPLE),
        max(CANVAS_MULTIPLE, round(nom_h / CANVAS_MULTIPLE) * CANVAS_MULTIPLE),
    )


def plan_segments(duration_seconds: float) -> list[int]:
    """Frame counts for one shot. Each count is on the 17k+5 grid and at most 362.

    The first row contributes all of its frames. Each later row repeats the previous
    row's last frame as its first frame, so it contributes length-1 new frames.
    """
    target = max(5, round(float(duration_seconds) * FPS))
    lengths: list[int] = []
    have = 0
    while not lengths or target - have > 4:
        raw = min(target, MAX_FRAMES) if not lengths else min(target - have + 1, MAX_FRAMES)
        length = align_frame_count(raw)
        if length > MAX_FRAMES:
            length = MAX_FRAMES
        lengths.append(length)
        have += length if len(lengths) == 1 else length - 1
        if len(lengths) > 24:
            break
    return lengths


def segment_plan(duration_seconds: float, opening: str) -> list[dict]:
    """One director row per sample. opening is 'keyframe' or 'tail' for the first row."""
    mode0 = opening if opening in ("keyframe", "tail") else "keyframe"
    rows = []
    for index, frames in enumerate(plan_segments(duration_seconds)):
        rows.append({
            "index": index,
            "frames": frames,
            "task": "fl2v",
            "opening": mode0 if index == 0 else "carry",
        })
    return rows


def steps_for(fast: bool) -> int:
    """8 steps to look at motion, 20 steps for the picture and the soundtrack."""
    return 8 if fast else 20

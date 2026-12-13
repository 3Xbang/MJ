"""Remember which character, scene, and prop pictures a keyframe was drawn from.

Video does not take those pictures again. It animates the keyframe. The stamp
lets a later video step refuse a still that was drawn from older assets.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

ASSET_KEYS = ("cast_picks", "cast_redo", "scene_redo", "scene_view_picks", "props_redo")
_PAIR = re.compile(r"^(.+?)\s*[:=：]\s*(\d+(?:\.\d+)?)$")


def pair_entries(text: str) -> list[tuple[str, float]]:
    found = []
    for item in re.split(r"[,;，；\n]+", str(text or "")):
        match = _PAIR.match(item.strip())
        if not match:
            continue
        value = float(match.group(2))
        if value:
            found.append((match.group(1).strip(), value))
    return sorted(found)


def ref_digest(project_path: str) -> str:
    """Same digest the page uses for uploaded reference pictures."""
    directory = os.path.join(project_path, "refs")
    if not os.path.isdir(directory):
        return ""
    items = []
    for name in sorted(entry for entry in os.listdir(directory) if entry.endswith(".png")):
        path = os.path.join(directory, name)
        try:
            with open(path, "rb") as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()
        except OSError:
            continue
        items.append((name, digest))
    if not items:
        return ""
    return hashlib.sha256(json.dumps(items, separators=(",", ":")).encode()).hexdigest()[:10]


def current_stamp(settings: dict | None, project_path: str = "") -> str:
    payload = {key: pair_entries((settings or {}).get(key, "")) for key in ASSET_KEYS}
    payload["refs"] = ref_digest(project_path) if project_path else ""
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:16]


def read_stamp(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, TypeError):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("assets") or "")


def read_used(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, TypeError):
        return {}
    used = data.get("used") if isinstance(data, dict) else None
    return used if isinstance(used, dict) else {}


def write_stamp(path: str, stamp: str, used: dict | None = None) -> None:
    if not stamp and not used:
        return
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    payload = {}
    if stamp:
        payload["assets"] = stamp
    if used:
        payload["used"] = used
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)


def video_needs_current_assets(state: dict, ref_sig: str) -> str:
    """Refuse video until the keyframe step has used the pictures selected now."""
    done = (state or {}).get("done") or {}
    if not done.get("3"):
        return "还没有首帧。视频从首帧开口，首帧用的是你选中的角色、场景和道具。请先画首帧。"
    used = ((state or {}).get("used") or {}).get("3") or {}
    if not used:
        return ""
    settings = (state or {}).get("settings") or {}
    if any(pair_entries(settings.get(key, "")) != pair_entries(used.get(key, "")) for key in ASSET_KEYS):
        return "角色、场景或道具已经换过。请先更新首帧，视频才会用上这些图。没换到的镜头会沿用原来的首帧。"
    if "refs" in used and (used.get("refs") or "") != (ref_sig or ""):
        return "你更换了参考图。请先更新首帧，视频才会用上新的参考图。"
    return ""

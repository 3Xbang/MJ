"""Per-shot people, props, and place. The analysis supplies defaults; the customer can replace them."""
from __future__ import annotations

import re

_SHOT = re.compile(r"^(shot_\d+|\d+)\s*[:=：]\s*(.*)$", re.IGNORECASE)
_PLACE = re.compile(r"^(.+?)(?:\s*[:|：]\s*([123]))?$")


def shot_id(key: str) -> str:
    text = str(key or "").strip()
    if text.isdigit():
        return f"shot_{int(text):03d}"
    match = re.match(r"^shot_(\d+)$", text, re.IGNORECASE)
    if match:
        return f"shot_{int(match.group(1)):03d}"
    return text


def parse_name_lists(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in str(text or "").splitlines():
        match = _SHOT.match(line.strip())
        if not match:
            continue
        names = [item.strip() for item in re.split(r"[,，、]+", match.group(2)) if item.strip()]
        out[shot_id(match.group(1))] = names
    return out


def parse_places(text: str) -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    for line in str(text or "").splitlines():
        match = _SHOT.match(line.strip())
        if not match:
            continue
        rest = match.group(2).strip()
        if not rest:
            continue
        place = _PLACE.match(rest)
        if not place or not place.group(1).strip():
            continue
        view = int(place.group(2) or 0)
        out[shot_id(match.group(1))] = (place.group(1).strip(), view)
    return out


def apply_shot_assets(shots: list | None, settings: dict | None) -> list:
    """Replace people, props, and place on each shot the customer edited."""
    settings = settings or {}
    people = parse_name_lists(settings.get("shot_cast"))
    props = parse_name_lists(settings.get("shot_props"))
    places = parse_places(settings.get("shot_place"))
    updated = []
    for shot in shots or []:
        if not isinstance(shot, dict):
            updated.append(shot)
            continue
        item = dict(shot)
        sid = shot_id(item.get("shot_id") or "")
        picked = False
        if sid in people:
            item["character_names"] = list(people[sid])
            picked = True
        if sid in props:
            item["props_list"] = list(props[sid])
            picked = True
        if sid in places:
            name, view = places[sid]
            item["scene_name"] = name
            if view:
                item["scene_view"] = view
            picked = True
        if picked:
            item["_picked"] = True
        updated.append(item)
    return updated


def assignment_matches(recorded: dict | None, shot: dict | None) -> bool:
    """True when this keyframe was drawn from the people, props, and place on the shot now."""
    shot = shot or {}
    if not recorded:
        return not shot.get("_picked")
    if list(recorded.get("cast") or []) != list(shot.get("character_names") or []):
        return False
    if list(recorded.get("props") or []) != list(shot.get("props_list") or []):
        return False
    if str(recorded.get("place") or "") != str(shot.get("scene_name") or "").strip():
        return False
    want = int(shot.get("scene_view") or 0)
    got = int(recorded.get("view") or 0)
    if want and got and want != got:
        return False
    return True

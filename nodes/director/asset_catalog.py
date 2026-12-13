"""The asset desk the customer edits by hand.

Characters, places, and props start from the script analysis. The customer
can add one, remove one, and redraw one without sending the others back
through analysis.
"""
from __future__ import annotations

import json


def parse_catalog(raw) -> dict:
    if isinstance(raw, dict):
        data = raw
    else:
        try:
            data = json.loads(raw or "{}")
        except (TypeError, json.JSONDecodeError):
            data = {}
    if not isinstance(data, dict):
        data = {}

    def rows(key: str) -> list[dict]:
        found = []
        for item in data.get(key) or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            found.append({"name": name, "look": str(item.get("look") or "").strip()})
        return found

    def names(key: str) -> list[str]:
        found = []
        for item in data.get(key) or []:
            if isinstance(item, str) and item.strip():
                found.append(item.strip())
            elif isinstance(item, dict) and str(item.get("name") or "").strip():
                found.append(str(item["name"]).strip())
        return found

    return {
        "cast_added": rows("cast_added"),
        "cast_removed": names("cast_removed"),
        "scene_added": rows("scene_added"),
        "scene_removed": names("scene_removed"),
        "prop_added": rows("prop_added"),
        "prop_removed": names("prop_removed"),
    }


def _keep(items: list, added: list[dict], removed: list[str], name_of, make) -> list:
    gone = set(removed)
    kept = []
    seen = set()
    for item in items or []:
        name = name_of(item)
        if not name or name in gone or name in seen:
            continue
        seen.add(name)
        kept.append(item)
    for row in added:
        name = row["name"]
        if name in gone or name in seen:
            continue
        seen.add(name)
        kept.append(make(row, len(kept) + 1))
    return kept


def merge_cast(cast: list | None, catalog: dict) -> list:
    def make(row, index):
        return {
            "name": row["name"],
            "appearance_en": row["look"],
            "role_type": "added",
            "gender": "",
        }
    return _keep(
        list(cast or []), catalog.get("cast_added") or [], catalog.get("cast_removed") or [],
        lambda item: str((item or {}).get("name") or "").strip(), make,
    )


def merge_scenes(scenes: list | None, catalog: dict) -> list:
    def make(row, index):
        look = row["look"] or row["name"]
        return {
            "scene_id": f"scene_added_{index:03d}",
            "scene_name": row["name"],
            "name": row["name"],
            "environment_prompt_en": look,
            "environment_description_en": look,
            "shot_appearances": [],
            "index": index,
        }
    return _keep(
        list(scenes or []), catalog.get("scene_added") or [], catalog.get("scene_removed") or [],
        lambda item: str((item or {}).get("scene_name") or (item or {}).get("name") or "").strip(),
        make,
    )


def merge_props(props: list | None, catalog: dict) -> list:
    def make(row, index):
        look = row["look"] or row["name"]
        return {
            "name": row["name"],
            "ai_prompt": look,
            "description_en": look,
            "prompt": look,
            "which_shots": [],
            "appears_in_shots": [],
            "index": index,
        }
    return _keep(
        list(props or []), catalog.get("prop_added") or [], catalog.get("prop_removed") or [],
        lambda item: str((item or {}).get("name") or (item or {}).get("prop_name") or "").strip(),
        make,
    )

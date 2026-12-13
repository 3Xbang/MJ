"""One person, one card.

A roster code such as ``R3 胖叔`` is 胖叔's label, not a second actor.
The same folding is applied when a finished analysis is read, so an
existing project does not need another full script pass to drop the duplicate.
"""
from __future__ import annotations

import re
from copy import deepcopy

_BARE_CODE = re.compile(r"R\d+")
_CODED_NAME = re.compile(r"(?:编号\s*)?(R\d+)\s*([\u4e00-\u9fff].*)")
_ROSTER = re.compile(r"(?:编号\s*)?R(\d+)\s+([^\s，,。；;：:\n]{1,12})")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def roster_map(script: str) -> dict[str, str]:
    """``编号 R3 胖叔`` maps the bare code R3 to 胖叔."""
    found = {}
    for match in _ROSTER.finditer(str(script or "")):
        name = match.group(2).strip()
        if _CJK.search(name):
            found[f"R{match.group(1)}"] = name
    return found


def person_name(name: str, roster: dict | None = None) -> str:
    """Fold a roster code onto the person's name. Other names stay as written."""
    text = str(name or "").strip()
    if not text:
        return ""
    roster = roster or {}
    if _BARE_CODE.fullmatch(text) and text in roster:
        return roster[text]
    match = _CODED_NAME.fullmatch(text)
    if not match:
        return text
    rest = match.group(2).strip()
    if not _CJK.search(rest):
        return text
    return person_name(rest, roster)


def merge_cast(cast: list | None, roster: dict | None = None) -> list:
    """Keep one record per person. A bare name wins over its roster code."""
    roster = roster or {}
    order = []
    chosen: dict[str, tuple[str, dict]] = {}
    for member in cast or []:
        if not isinstance(member, dict):
            continue
        raw = str(member.get("name") or "").strip()
        name = person_name(raw, roster)
        if not name:
            continue
        item = deepcopy(member)
        item["name"] = name
        if name not in chosen:
            order.append(name)
            chosen[name] = (raw, item)
            continue
        kept_raw, kept = chosen[name]
        if raw == name and kept_raw != name:
            if not str(item.get("appearance_en") or "").strip():
                item["appearance_en"] = kept.get("appearance_en")
            if not str(item.get("default_costume_en") or "").strip():
                item["default_costume_en"] = kept.get("default_costume_en")
            chosen[name] = (raw, item)
        elif not str(kept.get("appearance_en") or "").strip() and item.get("appearance_en"):
            kept["appearance_en"] = item["appearance_en"]
    return [chosen[name][1] for name in order]


def rewrite_shot_names(shots: list | None, roster: dict | None = None) -> list:
    """Point every shot at the person's name, without repeating them."""
    roster = roster or {}
    rewritten = []
    for shot in shots or []:
        if not isinstance(shot, dict):
            rewritten.append(shot)
            continue
        item = deepcopy(shot)
        names = []
        seen = set()
        for raw in item.get("character_names") or []:
            name = person_name(raw, roster)
            if name and name not in seen:
                seen.add(name)
                names.append(name)
        item["character_names"] = names
        rewritten.append(item)
    return rewritten


def apply_people(cast: list | None, shots: list | None, script: str = "") -> tuple[list, list]:
    """Return the cast and shots with roster codes folded into person names."""
    roster = roster_map(script)
    return merge_cast(cast, roster), rewrite_shot_names(shots, roster)

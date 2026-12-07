"""Places written in the scene box, with the shots each place appears in.

A paragraph that starts with one letter and a Chinese place name, and says
which shots it appears in, is one place. The letter is only a label. The
name and the shot numbers are read from that paragraph. Prose that does not
use this form stays untouched.
"""
from __future__ import annotations

import re

_ENTRY_RE = re.compile(
    r"(?m)^[ \t]*([A-Za-z])[ \t]*[、.．]?\s*(?=[\u4e00-\u9fff])"
    r"(.+?)(?=^[ \t]*[A-Za-z][ \t]*[、.．]?\s*[\u4e00-\u9fff]|\Z)",
    re.S,
)
_RANGE_RE = re.compile(r"第?\s*(\d+)\s*(?:至|到|-|—)\s*第?\s*(\d+)")
_SINGLE_RE = re.compile(r"第?\s*(\d+)")
_APPEAR_RE = re.compile(r"(?:只)?出现在(.+?)镜", re.S)
_HEADING_RE = re.compile(r"^(?:[（(][一二三四五六七八九十0-9]+[）)]|#{1,6}\s|【)")


def listed_places(text: str) -> list[dict]:
    """Return places only when at least two labeled paragraphs name their shots."""
    source = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    found = []
    seen = set()
    for match in _ENTRY_RE.finditer(source):
        key = match.group(1).upper()
        if key in seen:
            continue
        body = _opening_paragraph(match.group(2))
        if "出现在" not in body:
            continue
        shots = _shot_numbers(body)
        name = _place_name(body)
        if not shots or not name:
            continue
        seen.add(key)
        found.append({
            "key": key,
            "name": name,
            "shots": shots,
            "description": _description(body) or name,
        })
    return found if len(found) >= 2 else []


def assign_listed_places(shots: list[dict], places: list[dict]) -> bool:
    """Point each numbered shot at the place that lists it. Other shots stay."""
    if len(places or []) < 2:
        return False
    by_number = {}
    for place in places:
        for number in place["shots"]:
            by_number.setdefault(number, place)
    changed = False
    for index, shot in enumerate(shots or []):
        if not isinstance(shot, dict):
            continue
        place = by_number.get(_shot_number(shot, index))
        if not place:
            continue
        scene_id = f"scene_{place['key']}"
        fields = {
            "scene_id": scene_id,
            "scene_name": place["name"],
            "scene_name_en": place["name"],
            "scene_environment_en": place["description"],
            "scene_box_environment": True,
            "location": place["name"],
            "environment_scope": "place_only",
            "environment_people": [],
            "environment_props": [],
        }
        if any(shot.get(key) != value for key, value in fields.items()):
            changed = True
        shot.update(fields)
        environment = shot.get("environment")
        if isinstance(environment, dict):
            environment["description"] = place["description"]
            environment["location"] = place["name"]
            environment["scope"] = "place_only"
            environment["subject_scope"] = "place_only"
            environment["people"] = []
            environment["props"] = []
    return changed


def scene_records(places: list[dict], shots: list[dict]) -> list[dict]:
    """One asset row per listed place, in the order the scene box wrote them."""
    records = []
    for place in places or []:
        wanted = set(place["shots"])
        appearances = [
            shot.get("shot_id")
            for index, shot in enumerate(shots or [])
            if isinstance(shot, dict) and _shot_number(shot, index) in wanted and shot.get("shot_id")
        ]
        records.append({
            "scene_id": f"scene_{place['key']}",
            "scene_name": place["name"],
            "scene_name_en": place["name"],
            "shot_appearances": appearances,
            "environment_prompt_en": place["description"],
        })
    return records


def _opening_paragraph(body: str) -> str:
    """The lettered place is its opening paragraph.

    Later lines in the scene box are film rules. They stay in the box for the
    script read, and they are not copied into this place's empty-set picture.
    """
    kept = []
    for line in str(body or "").splitlines():
        stripped = line.strip()
        if _HEADING_RE.match(stripped):
            break
        if not stripped:
            if kept:
                break
            continue
        if kept:
            break
        kept.append(stripped)
    return " ".join(kept).strip()


def _place_name(body: str) -> str:
    head = re.split(r"[。\n]", body, maxsplit=1)[0]
    name = re.split(r"[，,]", head, maxsplit=1)[0].strip()
    return re.sub(r"[。．.\s]+$", "", name)


def _description(body: str) -> str:
    return re.sub(r"(?:只)?出现在.+?镜[。.]?", "", body, count=1, flags=re.S).strip()


def _shot_numbers(body: str) -> list[int]:
    window = body
    appear = _APPEAR_RE.search(body)
    if appear:
        window = appear.group(1)
    numbers = []
    seen = set()

    def add(number: int) -> None:
        if number > 0 and number not in seen:
            seen.add(number)
            numbers.append(number)

    for match in _RANGE_RE.finditer(window):
        start, end = int(match.group(1)), int(match.group(2))
        if start > end:
            start, end = end, start
        if end - start > 200:
            continue
        for number in range(start, end + 1):
            add(number)
    rest = _RANGE_RE.sub(" ", window)
    for match in _SINGLE_RE.finditer(rest):
        add(int(match.group(1)))
    return numbers


def _shot_number(shot: dict, index: int) -> int:
    match = re.search(r"(\d+)", str(shot.get("shot_id") or ""))
    return int(match.group(1)) if match else index + 1

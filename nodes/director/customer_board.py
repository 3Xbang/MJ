"""A customer storyboard is optional. Segments in it are the shots.

Rules written above those segments stay text. The language model is told to
obey that text. This module does not interpret what the rules mean.
"""
from __future__ import annotations

import re

from ai_film_editor_nodes.nodes.director.screenplay_sections import analysis_script, compose, split_sections

_SEGMENT_RE = re.compile(
    r"^[ \t]*(?:第[ \t]*\d{1,3}[ \t]*段|镜(?:头)?[ \t]*\d{1,4})\b.*$",
    re.MULTILINE,
)
_SHOT_NO_RE = re.compile(r"镜(?:头)?[ \t]*(\d{1,4})")
_MIRROR_HEAD_RE = re.compile(r"^镜(?:头)?[ \t]*\d{1,4}\b")
_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)[ \t]*到[ \t]*(\d+(?:\.\d+)?)[ \t]*秒")
_CLOCK_RE = re.compile(r"(\d+(?:\.\d+)?)\s*秒")


def split_customer_board(text: str) -> dict:
    """Split a customer storyboard into rules and shots.

    A segment starts on ``第 01 段`` or on ``镜 44``. Segments that name the
    same ``镜`` number stay one shot, in order. Text before the first segment
    is the rules. A document with no segment is rules only.
    """
    source = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    marks = list(_SEGMENT_RE.finditer(source))
    if not marks:
        return {"rules": source.strip(), "shots": []}
    segments = []
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(source)
        header = mark.group(0).strip()
        # 「镜 44  6 秒  全景」把景别和机位写在同一行，整行都要留给这一镜。
        if _MIRROR_HEAD_RE.match(header):
            body = source[mark.start():end].strip()
        else:
            body = source[mark.end():end].strip()
        shot_no = _SHOT_NO_RE.search(header)
        span = _RANGE_RE.search(header)
        seconds = None
        if span:
            seconds = float(span.group(2)) - float(span.group(1))
            if seconds <= 0:
                seconds = None
        elif (clock := _CLOCK_RE.search(header)):
            seconds = float(clock.group(1))
        segments.append({
            "prompt": body or header,
            "seconds": seconds,
            "shot_number": int(shot_no.group(1)) if shot_no else None,
        })
    shots: list[dict] = []
    for segment in segments:
        number = segment["shot_number"]
        if shots and number is not None and shots[-1]["shot_number"] == number:
            shots[-1]["prompts"].append(segment["prompt"])
            shots[-1]["seconds"].append(segment["seconds"])
            continue
        shots.append({
            "shot_number": number if number is not None else len(shots) + 1,
            "prompts": [segment["prompt"]],
            "seconds": [segment["seconds"]],
        })
    for shot in shots:
        seconds = shot["seconds"]
        shot["duration"] = sum(seconds) if seconds and all(item is not None for item in seconds) else None
    return {"rules": source[:marks[0].start()].strip(), "shots": shots}


def split_ruled_prompts(raw: str, expected: int) -> list[str]:
    """Split a plain-text reply into one prompt per segment. A bad count returns nothing."""
    parts = [part.strip() for part in re.split(r"\n[ \t]*---[ \t]*\n", str(raw or "")) if part.strip()]
    if expected > 0 and len(parts) == expected:
        return parts
    return []


def rules_clause(rules: str, boundaries_fixed: bool = False) -> str:
    """Tell the model to obey customer rules. Empty when the customer wrote none."""
    text = str(rules or "").strip()
    if not text:
        return ""
    lead = (
        "Customer production rules follow. Obey them when you describe a shot, choose a place, "
        "name a person, or write a generation prompt. Where a rule conflicts with a default in "
        "your instructions, follow the rule. Do not add a rule the customer did not write."
    )
    if boundaries_fixed:
        lead += " The shot boundaries already given in this message stay as given."
    return lead + "\n\n" + text


def compose_shot_script(script: str, board: dict) -> str:
    """Screenplay context plus one heading per customer shot.

    The camera box is left out so its rows are not a second shot list.
    """
    found = split_sections(script)
    if found:
        context = compose(found.get("剧情", ""), "", found.get("场景", ""), found.get("道具", ""))
    else:
        context = str(script or "").strip()
    blocks = [context] if context else []
    for index, shot in enumerate(board.get("shots") or [], start=1):
        duration = shot.get("duration")
        label = f"（{duration:g} 秒）" if isinstance(duration, (int, float)) else ""
        body = "\n\n".join(shot.get("prompts") or [])
        number = int(shot.get("shot_number") or index)
        blocks.append(f"### 镜头 {number:03d}{label}\n{body}")
    return "\n\n".join(blocks)


def job_script(settings: dict | None) -> str:
    """The script analysis reads. A customer segment list replaces the shot list."""
    script = analysis_script(settings)
    board = split_customer_board((settings or {}).get("script_board") or "")
    if not board["shots"]:
        return script
    return compose_shot_script(script, board)


def board_for_script(script: str, board_text: str) -> str:
    """Compose only when the segment text is not already the script."""
    board = split_customer_board(board_text)
    prompts = [prompt for shot in board["shots"] for prompt in shot["prompts"]]
    if not prompts or all(prompt in script for prompt in prompts):
        return script
    return compose_shot_script(script, board)

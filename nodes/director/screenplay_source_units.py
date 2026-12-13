"""Deterministic source spans used to plan and validate screenplay batches."""
from __future__ import annotations

import re

from ai_film_editor_nodes.nodes.director.screenplay_sections import section_span

# A line-scoped explicit shot heading is a hard source boundary.  The heading
# stays in the same unit as its body so an action, expression, or dialogue
# cannot be split between parser batches.
EXPLICIT_SHOT_HEADER_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*)?(?:镜头|shots?)[ \t]*(?:[_#.\-—:：]?[ \t]*)?"
    r"(?P<number>\d{1,4})"
    r"(?:[ \t]*(?:[（(][^)）\n]{0,40}[)）]|[-—:：][^\n]{0,80}))?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
# A storyboard row is one shot: the line starts with the shot number and the
# next field is its duration. Overview prose and a later teleprompter line
# such as "01：（无）" do not match.
STORYBOARD_ROW_RE = re.compile(
    r"^[ \t]*\|?[ \t]*(?P<number>\d{1,3})[ \t]*\|?[ \t]+"
    r"(?P<duration>\d+(?:\.\d+)?)\s*(?:s|秒)\b",
    re.IGNORECASE | re.MULTILINE,
)
# A cast list or scene schedule is production context. It names who and where,
# but it is not a shot, and coverage must not demand a picture for it.
_CATALOG_HEADING_RE = re.compile(
    r"^(?:#{1,6}[ \t]*)?(?:\d+(?:\.\d+)+[ \t]*)?"
    r"(?:人物表|角色表|演员表|人物造型|场次表|场景表|物件清单|全局视觉|视觉风格|视觉设定)\b"
)
_ROSTER_RE = re.compile(
    r"^(?:[-*][ \t]*)?(?:编号[ \t]*)?R\d+\b"
    r"|^(?:[-*][ \t]*)?场[ \t]*\d+[ \t]*[：:]"
    r"|^(?:[-*][ \t]*)?S\d+(?:[ \t]|[：:.—\-])"
)
_SHOT_BODY_RE = re.compile(
    r"(?:^|\n)[ \t]*"
    r"(?:动作(?:开始|过程|结束)?|光线|台词|对白|首帧提示词|首帧|画面事实|画面|入画|运镜|表情|道具|地点)"
    r"[ \t]*[：:]"
)
# A written card is already one shot: "P-01: 0至3秒 画面：…" or a block that
# starts with 动作：/画面： and continues through 光线, 台词, 首帧.
_CARD_START_RE = re.compile(
    r"^(?:P|片)[-_ ]*(?P<number>\d{1,4})(?:\b|[：:\s])",
    re.IGNORECASE,
)
_MIRROR_RE = re.compile(r"^镜(?:头)?[ \t]*(?P<number>\d{1,4})\b")
_CARD_CONTINUE_RE = re.compile(
    r"^(?:动作(?:开始|过程|结束)|光线|台词|对白|首帧提示词|首帧|入画|运镜|表情|道具|地点)"
    r"[ \t]*[：:]"
)
_CARD_OPEN_RE = re.compile(
    r"^(?:动作|画面事实|画面)[ \t]*[：:]"
)
_ACTION_OPEN_RE = re.compile(r"^动作[ \t]*[：:]")


def _trimmed_unit(source: str, start: int, end: int, unit_id: str, **metadata) -> dict:
    raw = source[start:end]
    left = len(raw) - len(raw.lstrip())
    right = len(raw.rstrip())
    if left >= right:
        return {}
    return {
        "unit_id": unit_id,
        "start": start + left,
        "end": start + right,
        "text": source[start + left:start + right],
        **metadata,
    }


def _explicit_units(source: str, markers: list[re.Match]) -> list[dict]:
    units: list[dict] = []
    preamble = _trimmed_unit(source, 0, markers[0].start(), "context_001",
                              is_context=True, is_explicit_shot=False)
    if preamble:
        units.append(preamble)
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(source)
        unit = _trimmed_unit(
            source, marker.start(), end, f"unit_{index + 1:03d}",
            is_context=False, is_explicit_shot=True,
            shot_number=int(marker.group("number")),
        )
        if unit:
            units.append(unit)
    return units


def _storyboard_units(source: str, markers: list[re.Match]) -> list[dict]:
    """One table row is one shot. Later sections stay outside the last row."""
    units: list[dict] = []
    preamble = _trimmed_unit(source, 0, markers[0].start(), "context_001",
                              is_context=True, is_explicit_shot=False)
    if preamble:
        units.append(preamble)
    for index, marker in enumerate(markers):
        line_end = source.find("\n", marker.start())
        if line_end < 0:
            line_end = len(source)
        unit = _trimmed_unit(
            source, marker.start(), line_end, f"unit_{index + 1:03d}",
            is_context=False, is_explicit_shot=True,
            shot_number=int(marker.group("number")),
        )
        if unit:
            units.append(unit)
    line_end = source.find("\n", markers[-1].start())
    if line_end < 0:
        line_end = len(source)
    trailing = _trimmed_unit(source, line_end, len(source), "context_tail",
                              is_context=True, is_explicit_shot=False)
    if trailing:
        units.append(trailing)
    return units


def source_units_with_offsets(source_text: str) -> list[dict]:
    """Return ordered, non-overlapping source units with stable offsets.

    Explicit shot headings take precedence over sentence/paragraph splitting.
    A pre-heading context unit is retained for prompts but is marked as context
    and is never assigned to a shot range.  Ordinary screenplay line breaks are
    action/fragment boundaries, while a single line is never split merely to
    reach a requested shot count.
    """
    source = str(source_text or "")
    markers = list(EXPLICIT_SHOT_HEADER_RE.finditer(source))
    if markers:
        return _explicit_units(source, markers)
    rows = list(STORYBOARD_ROW_RE.finditer(source))
    camera_span = section_span(source, "拍摄")
    if camera_span is not None:
        start, end = camera_span
        rows = [row for row in rows if start <= row.start() < end]
    if rows:
        return _storyboard_units(source, rows)
    cards = _shot_card_units(source)
    if cards:
        return cards

    boundary = re.compile(
        r"\r?\n+|(?<=[。！？!?])\s+|(?<=[。！？!?])(?=[\u4e00-\u9fff])|(?<=[.!?])\s+"
    )
    units = []
    start = 0
    for match in boundary.finditer(source):
        unit = _trimmed_unit(source, start, match.start(), f"unit_{len(units) + 1:03d}",
                              is_context=False, is_explicit_shot=False)
        if unit:
            units.append(unit)
        start = match.end()
    unit = _trimmed_unit(source, start, len(source), f"unit_{len(units) + 1:03d}",
                         is_context=False, is_explicit_shot=False)
    if unit:
        units.append(unit)
    if units and len(units) > 1 and re.match(
            r"^\s*(?:[【\[]?(?:场景|SCENE)(?:\s|[一二三四五六七八九十0-9：:.-]|$)|"
            r"[【\[]?(?:INT\.|EXT\.|INT/EXT|TITLE|PROLOGUE|EPILOGUE|MONTAGE)\b)",
            units[0]["text"], re.IGNORECASE):
        # Scene structure belongs to the first visual fragment. Keeping the
        # heading with its first action preserves the established one-block
        # provenance and prevents a heading-only unit from consuming a shot.
        merged = _trimmed_unit(source, units[0]["start"], units[1]["end"],
                               "unit_001", is_context=False, is_explicit_shot=False)
        units = [merged] + units[2:]
        for index, unit in enumerate(units, 1):
            unit["unit_id"] = f"unit_{index:03d}"
    return _apply_catalog_context(source, units)


def _card_line_kind(text: str) -> str:
    """Classify one source line as a shot card, a card field, or other prose."""
    line = str(text or "").strip()
    line = re.sub(r"^(?:[-*•][ \t]+)", "", line)
    if not line:
        return "blank"
    if _MIRROR_RE.match(line):
        return "mirror"
    if _CARD_START_RE.match(line):
        return "card"
    if _CARD_CONTINUE_RE.match(line):
        return "continue"
    if _CARD_OPEN_RE.match(line):
        return "open"
    return "prose"


def _shot_card_units(source: str) -> list[dict] | None:
    """One written shot card is one shot. Rules and headings stay context.

    Ordinary prose has no card, and this returns None so duration planning
    still applies. A card opens on ``P-01`` or on ``动作：`` / ``画面：``.
    Following fields such as 光线, 台词 and 首帧 stay on that same card.
    """
    spans = []
    index = 0
    while index < len(source):
        newline = source.find("\n", index)
        end = len(source) if newline < 0 else newline + 1
        spans.append((index, end))
        if newline < 0:
            break
        index = end
    if not any(_card_line_kind(source[start:end]) in {"mirror", "card", "open", "continue"}
               for start, end in spans):
        return None

    regions = []
    current = None

    def close():
        nonlocal current
        if current:
            regions.append(current)
            current = None

    for start, end in spans:
        kind = _card_line_kind(source[start:end])
        if kind == "blank":
            if current:
                current = (current[0], end, current[2], current[3])
            elif regions and regions[-1][2] == "context":
                regions[-1] = (regions[-1][0], end, "context", None)
            continue
        if kind == "mirror":
            close()
            number = int(_MIRROR_RE.match(
                re.sub(r"^(?:[-*•][ \t]+)", "", source[start:end].strip())
            ).group("number"))
            current = (start, end, "mirror", number)
            continue
        if kind == "card":
            close()
            number = int(_CARD_START_RE.match(
                re.sub(r"^(?:[-*•][ \t]+)", "", source[start:end].strip())
            ).group("number"))
            current = (start, end, "shot", number)
            continue
        if current and current[2] == "mirror":
            current = (current[0], end, "mirror", current[3])
            continue
        if kind == "open":
            bare = re.sub(r"^(?:[-*•][ \t]+)", "", source[start:end].strip())
            picture_already = bool(re.search(r"画面(?:事实)?[ \t]*[：:]", source[current[0]:current[1]])) if current else False
            # A P-card keeps a following 画面 line when the heading has no picture yet.
            # 动作： always opens the next shot, and a second 画面 does too.
            if (current and current[2] == "shot" and current[3] is not None
                    and not _ACTION_OPEN_RE.match(bare) and not picture_already):
                current = (current[0], end, "shot", current[3])
                continue
            close()
            current = (start, end, "shot", None)
            continue
        if kind == "continue" and current and current[2] == "shot":
            current = (current[0], end, "shot", current[3])
            continue
        close()
        if regions and regions[-1][2] == "context":
            regions[-1] = (regions[-1][0], end, "context", None)
        else:
            regions.append((start, end, "context", None))
    close()

    units = []
    context_n = 1
    shot_n = 1
    for start, end, role, number in regions:
        if role in {"shot", "mirror"}:
            unit = _trimmed_unit(
                source, start, end, f"unit_{shot_n:03d}",
                is_context=False, is_explicit_shot=True,
                shot_number=int(number or shot_n),
            )
            shot_n += 1
        else:
            unit = _trimmed_unit(
                source, start, end, f"context_{context_n:03d}",
                is_context=True, is_explicit_shot=False,
            )
            context_n += 1
        if unit:
            units.append(unit)
    return units or None


def _catalog_unit(text: str) -> bool:
    """A cast sheet, scene schedule, or one of their rows. Not a shot card."""
    raw = str(text or "").strip()
    if not raw or _SHOT_BODY_RE.search(raw):
        return False
    first = re.sub(r"^#{1,6}[ \t]*", "", raw.splitlines()[0].strip())
    if _CATALOG_HEADING_RE.match(first) or _ROSTER_RE.match(first):
        return True
    compact = re.sub(r"\s+", " ", raw)
    return bool(re.search(r"(?:人物表|场次表|角色表|演员表)", compact)) and bool(
        re.search(r"(?:编号[ \t]*R\d+|场[ \t]*\d+[ \t]*[：:]|S\d+[ \t])", compact)
    )


def _apply_catalog_context(source: str, units: list[dict]) -> list[dict]:
    """Pull cast lists and scene schedules out of the shot-unit sequence."""
    result = []
    context_n = 1
    shot_n = 1
    for unit in units:
        if unit.get("is_explicit_shot") or unit.get("is_context"):
            result.append(unit)
            continue
        text = unit["text"]
        body = _SHOT_BODY_RE.search(text)
        if body and body.start() > 0 and _catalog_unit(text[:body.start()]):
            prefix = _trimmed_unit(
                source, unit["start"], unit["start"] + body.start(),
                f"context_{context_n:03d}", is_context=True, is_explicit_shot=False,
            )
            context_n += 1
            if prefix:
                result.append(prefix)
            text = text[body.start():]
            start = unit["start"] + body.start()
        else:
            start = unit["start"]
        if _catalog_unit(text):
            piece = _trimmed_unit(
                source, start, unit["end"], f"context_{context_n:03d}",
                is_context=True, is_explicit_shot=False,
            )
            context_n += 1
            if piece:
                result.append(piece)
            continue
        piece = _trimmed_unit(
            source, start, unit["end"], f"unit_{shot_n:03d}",
            is_context=False, is_explicit_shot=False,
        )
        shot_n += 1
        if piece:
            result.append(piece)
    return result


def refine_source_units(source_text: str, minimum_count: int) -> list[dict]:
    """Split only punctuation-delimited fragments for generic batch planning.

    Every returned fragment is a contiguous verbatim source slice. If the
    screenplay has no further action boundary, the original units are returned
    so the caller can reject an impossible plan instead of fabricating shots.
    """
    source = str(source_text or "")
    units = source_units_with_offsets(source)
    if len(units) >= int(minimum_count):
        return units
    for separator in (
        re.compile(r"(?<=[;；])(?:[ \t]+|(?=[\u4e00-\u9fff]))"),
        re.compile(r"(?<=[,，])(?:[ \t]+|(?=[\u4e00-\u9fff]))"),
    ):
        refined = []
        for unit in units:
            text = source[unit["start"]:unit["end"]]
            starts = [unit["start"]]
            starts.extend(unit["start"] + match.end() for match in separator.finditer(text))
            starts = [unit["start"]] + sorted(set(
                value for value in starts if unit["start"] < value < unit["end"]
            ))
            edges = starts + [unit["end"]]
            for start, end in zip(edges, edges[1:]):
                piece = _trimmed_unit(source, start, end, "pending",
                                      is_context=bool(unit.get("is_context")),
                                      is_explicit_shot=False)
                if piece:
                    refined.append(piece)
        if len(refined) > len(units):
            units = refined
            if len(units) >= int(minimum_count):
                break
    for index, unit in enumerate(units, 1):
        unit["unit_id"] = f"unit_{index:03d}"
    return units


def explicit_shot_units(units: list[dict]) -> list[dict]:
    """Return only explicit shot units, preserving screenplay order."""
    return [unit for unit in units if unit.get("is_explicit_shot")]


_HEADING_DURATION_RE = re.compile(
    r"[（(]\s*(\d+(?:\.\d+)?)\s*(?:秒|s|sec|seconds)\s*[)）]",
    re.IGNORECASE,
)
_SPAN_DURATION_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:至|到|—|–|-)\s*(\d+(?:\.\d+)?)\s*(?:秒|s)\b",
    re.IGNORECASE,
)
_CLOCK_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:秒|s)\b", re.IGNORECASE)


_ROW_DURATION_RE = re.compile(
    r"^[ \t|]*\d{1,3}[ \t|]+(\d+(?:\.\d+)?)\s*(?:s|秒)\b",
    re.IGNORECASE,
)


def heading_duration_seconds(text: str):
    """Read a heading duration or the duration column of a storyboard row."""
    first = str(text or "").splitlines()[0] if text else ""
    match = _HEADING_DURATION_RE.search(first)
    if match:
        return float(match.group(1))
    span = _SPAN_DURATION_RE.search(first)
    if span:
        start, end = float(span.group(1)), float(span.group(2))
        if end > start:
            return end - start
    clock = _CLOCK_DURATION_RE.search(first)
    if clock:
        return float(clock.group(1))
    row = _ROW_DURATION_RE.match(first)
    return float(row.group(1)) if row else None


def explicit_shot_plan(source_text: str) -> list[dict]:
    """Return one entry per numbered shot heading, in screenplay order.

    ``duration_seconds`` is the number written on that heading, or None when
    the heading does not state a duration.
    """
    plan = []
    for unit in explicit_shot_units(source_units_with_offsets(source_text)):
        plan.append({
            "shot_number": int(unit.get("shot_number") or 0),
            "duration_seconds": heading_duration_seconds(unit.get("text", "")),
        })
    return plan


def film_shot_count(script: str, duration_seconds: int, seconds_per_shot: int) -> int:
    """Numbered headings are the shot count. Other scripts use duration ÷ seconds."""
    plan = explicit_shot_plan(script)
    if plan:
        return len(plan)
    seconds = max(1, int(seconds_per_shot or 1))
    return max(1, round(int(duration_seconds or 0) / seconds))

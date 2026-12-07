"""Split a screenplay into the four analysis inputs.

剧情 is action and dialogue. 拍摄 is shot number, duration, and camera.
场景 is place and light. 道具 is the prop list. A script with only the
old single box stays one document, with no headings added.
"""
from __future__ import annotations

import re

_SECTION_RE = re.compile(r"^[ \t]*# (剧情|拍摄|场景|道具)[ \t]*$", re.MULTILINE)


def compose(plot: str = "", camera: str = "", scene: str = "", props: str = "") -> str:
    """Join the four boxes. An empty camera, scene, and props box leaves the plot unchanged."""
    plot = str(plot or "").strip()
    extras = [("拍摄", camera), ("场景", scene), ("道具", props)]
    filled = [(name, str(value or "").strip()) for name, value in extras if str(value or "").strip()]
    if not filled:
        return plot
    parts = []
    if plot:
        parts.append("# 剧情\n" + plot)
    parts.extend(f"# {name}\n{value}" for name, value in filled)
    return "\n\n".join(parts)


def analysis_script(settings: dict | None) -> str:
    s = settings or {}
    return compose(
        s.get("script", ""),
        s.get("script_camera", ""),
        s.get("script_scene", ""),
        s.get("script_props", ""),
    )


def split_sections(script: str) -> dict[str, str]:
    """Return named sections. An ordinary script with no headings returns an empty dict."""
    text = str(script or "")
    matches = list(_SECTION_RE.finditer(text))
    if not matches:
        return {}
    found = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        found[match.group(1)] = text[match.end():end].strip()
    return found


def section_span(script: str, name: str) -> tuple[int, int] | None:
    """Character range of one section body, including its heading line."""
    text = str(script or "")
    matches = list(_SECTION_RE.finditer(text))
    for index, match in enumerate(matches):
        if match.group(1) != name:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        return match.start(), end
    return None


def section_guide(script: str) -> str:
    """Tell the parser which heading answers which question. Empty for an ordinary script."""
    found = split_sections(script)
    if not found:
        return ""
    return (
        "This screenplay is split by headings. "
        "# 剧情 is what happens and what is said. "
        "# 拍摄 is the shot number, duration, shot size, and camera; frame layout comes from this heading. "
        "# 场景 is place, time, and light only. "
        "# 道具 is the only prop list. Do not invent a prop from the other headings. "
    )

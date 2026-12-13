"""
Web UI backend. Registers /afe/* routes on ComfyUI's own web server, so the UI is reachable at the
same address as ComfyUI (no extra port):    http://<pod>:<comfyui-port>/afe/

The browser talks to these routes; the routes queue ComfyUI API prompts built by graphs.py through
ComfyUI's normal /prompt endpoint, then read the results back from /history and save a compact
project state next to the generated files:
    <output>/afe_projects/<project>/ui_state.json   settings + results shown by the UI
    <output>/afe_projects/<project>/analysis.json   shots + cast (read by AFE_AnalysisLoader)
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import time
from urllib.parse import quote

from aiohttp import ClientSession, ClientTimeout, web

from ai_film_editor_nodes.webui import graphs
from ai_film_editor_nodes.nodes.director.script_analysis_session import (
    AnalysisSessionStore, DEFAULT_BATCH_SIZE, script_signature,
)
from ai_film_editor_nodes.nodes.director.asset_catalog import merge_cast, merge_props, merge_scenes, parse_catalog
from ai_film_editor_nodes.nodes.director.shot_assets import apply_shot_assets
from ai_film_editor_nodes.nodes.video.asset_stamp import read_used
from ai_film_editor_nodes.nodes.director.cast_names import apply_people, person_name, roster_map
from ai_film_editor_nodes.nodes.video.asset_stamp import ref_digest, video_needs_current_assets
from ai_film_editor_nodes.nodes.director.customer_board import job_script
from ai_film_editor_nodes.nodes.director.scene_places import (
    assign_listed_places, listed_places, scene_records,
)
from ai_film_editor_nodes.nodes.director.screenplay_source_units import film_shot_count
from ai_film_editor_nodes.nodes.director.script_full_parser_node import (
    _build_scene_map, _source_units_with_offsets, _ordered_scene_blocks,
)
from ai_film_editor_nodes.nodes.video.shot_continuity import link_shots

logger = logging.getLogger("AFE_WebUI")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
MIME_NO_CACHE = {"Cache-Control": "no-store"}
# settings that decide what a step produced; the UI compares them with the current choices
USED_KEYS = ("cast_picks", "cast_redo", "scene_redo", "scene_view_picks", "kf_picks", "kf_redo", "kf_variants",
             "kf_notes", "props_notes", "props_redo", "shot_cast", "shot_props", "shot_place",
             "video_redo", "long_takes", "shot_links", "skip_shots")


# ── project files ─────────────────────────────────────────────────────────────

REF_KINDS = ("cast", "scene", "prop")
MAX_REF_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_REF_PIXELS = 25_000_000
MAX_REF_DIMENSION = 8192


def ref_filename(kind: str, name: str) -> str:
    """Must stay identical to nodes.video._common.ref_filename()."""
    return f"{kind}_{hashlib.md5((name or '').strip().lower().encode('utf-8')).hexdigest()[:10]}.png"


def reclaim_failed_analysis_batch(session_store, batch: dict) -> dict:
    """The analyze button reruns a failed shot instead of stopping in front of it."""
    if not isinstance(batch, dict) or batch.get("status") != "failed" or not batch.get("batch_index"):
        return batch
    session_store.retry(int(batch["batch_index"]))
    return session_store.claim_next()


def safe_project_name(name: str) -> str:
    """Must stay identical to nodes.video._common.project_dir()'s sanitising."""
    return "".join(c for c in (name or "").strip() if c.isalnum() or c in "-_ ").strip() or "afe_project"


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def file_url(project: str, rel: str, project_path: str) -> str:
    full = os.path.join(project_path, rel)
    mtime = int(os.path.getmtime(full)) if os.path.exists(full) else 0
    return f"/afe/api/file?project={quote(project)}&path={quote(rel)}&t={mtime}"


def view_urls(entry: dict) -> list[str]:
    return [f"/view?filename={quote(i['filename'])}&subfolder={quote(i.get('subfolder', ''))}"
            f"&type={i.get('type', 'output')}" for i in entry.get("images", [])]


# ── turning ComfyUI history into UI state ────────────────────────────────────

def _first_json(entry: dict, key: str, default=None):
    vals = entry.get(key) or []
    if not vals:
        return default
    try:
        return json.loads(vals[0])
    except Exception:
        return default


def _text(entry: dict) -> str:
    return "\n".join(str(t) for t in (entry.get("text") or []))


def _validate_analysis_payload(analysis: dict) -> None:
    """Reject incomplete, duplicated, or reordered current-schema parser results."""
    if not isinstance(analysis, dict) or analysis.get("schema_version") != "afe-analysis-v1":
        raise ValueError("剧本分析缺少当前版本的结构化来源清单，请重新运行分析。")
    shots = analysis.get("shots")
    if not isinstance(shots, list) or not shots:
        raise ValueError("剧本分析没有返回分镜，请检查剧本内容是否完整。")
    if analysis.get("analysis_status") != "complete":
        raise ValueError("剧本分析尚未完成，已阻止保存，请重新运行分析。")
    expected_count = analysis.get("expected_shot_count")
    if not isinstance(expected_count, int) or expected_count <= 0 or expected_count != len(shots):
        raise ValueError(
            f"剧本分析分镜数量不完整：清单要求 {expected_count} 个，实际返回 {len(shots)} 个。"
        )

    manifest = analysis.get("source_manifest")
    if not isinstance(manifest, list) or not manifest:
        raise ValueError("剧本分析缺少有效的原文来源清单。")
    manifest_ids = {}
    manifest_units = {}
    all_units = set()
    for position, item in enumerate(manifest):
        if not isinstance(item, dict) or not str(item.get("source_block_id") or "").strip():
            raise ValueError(f"原文来源清单第 {position + 1} 项无效。")
        block_id = str(item["source_block_id"])
        if block_id in manifest_ids:
            raise ValueError(f"原文来源清单重复：{block_id}")
        if item.get("order") != position:
            raise ValueError(f"原文来源清单顺序错误：{block_id}")
        unit_ids = item.get("unit_ids")
        context_only = bool(item.get("context_only"))
        if (not isinstance(unit_ids, list)
                or (not unit_ids and not context_only)
                or any(not str(unit).strip() for unit in unit_ids)):
            raise ValueError(f"原文来源清单 {block_id} 缺少完整原文单元。")
        normalized_units = [str(unit).strip() for unit in unit_ids]
        if len(set(normalized_units)) != len(normalized_units):
            raise ValueError(f"原文来源清单重复原文单元：{block_id}")
        overlap = {(block_id, unit) for unit in normalized_units}.intersection(all_units)
        if overlap:
            raise ValueError(f"原文来源清单重复原文单元：{block_id}")
        manifest_ids[block_id] = position
        manifest_units[block_id] = normalized_units
        all_units.update((block_id, unit) for unit in normalized_units)

    if not all_units:
        raise ValueError("剧本分析原文来源清单没有可用于分镜的 source unit。")

    errors = []
    seen = set()
    covered_units = set()
    evidence_positions = []
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            errors.append(f"shot_{index + 1:03d}: 分镜不是结构化对象")
            continue
        shot_id = str(shot.get("shot_id") or f"shot_{index + 1:03d}")
        if shot_id in seen:
            errors.append(f"{shot_id}: 分镜编号重复")
        seen.add(shot_id)
        required = ("scene_id", "scene_occurrence_id", "source_block_id", "section_type")
        missing = [key for key in required if not str(shot.get(key) or "").strip()]
        if missing:
            errors.append(f"{shot_id}: 缺少 {', '.join(missing)}")
        if shot.get("scene_assignment_error") or shot.get("source_validation_error"):
            errors.append(f"{shot_id}: 原文来源未验证")
        block_id = str(shot.get("source_block_id") or "")
        if block_id not in manifest_ids:
            errors.append(f"{shot_id}: source_block_id 不在原文来源清单中")
            continue
        unit_ids = shot.get("source_unit_ids")
        if not isinstance(unit_ids, list) or not unit_ids:
            errors.append(f"{shot_id}: 缺少可验证的 source_unit_ids")
            continue
        normalized_units = [str(unit).strip() for unit in unit_ids]
        if len(set(normalized_units)) != len(normalized_units):
            errors.append(f"{shot_id}: source_unit_ids 重复")
            continue
        unknown = [unit for unit in normalized_units if unit not in manifest_units[block_id]]
        if unknown:
            errors.append(f"{shot_id}: source_unit_ids 不属于 {block_id}")
            continue
        unit_positions = [manifest_units[block_id].index(unit) for unit in normalized_units]
        if unit_positions != sorted(unit_positions):
            errors.append(f"{shot_id}: source_unit_ids 未按原文顺序排列")
            continue
        duplicate = [(block_id, unit) for unit in normalized_units if (block_id, unit) in covered_units]
        if duplicate:
            errors.append(f"{shot_id}: 重复覆盖原文单元 {', '.join(unit for _, unit in duplicate)}")
        covered_units.update((block_id, unit) for unit in normalized_units)
        evidence_positions.append((manifest_ids[block_id], manifest_units[block_id].index(normalized_units[0]), shot_id))

    missing_units = sorted(all_units - covered_units)
    if missing_units:
        errors.append("遗漏原文单元：" + ", ".join(f"{block}:{unit}" for block, unit in missing_units[:20]))
    if covered_units - all_units:
        errors.append("出现清单外原文单元：" + ", ".join(f"{block}:{unit}" for block, unit in sorted(covered_units - all_units)[:20]))
    if evidence_positions != sorted(evidence_positions):
        errors.append("分镜来源顺序与原文来源清单不一致")
    if errors:
        raise ValueError(
            "剧本分析被阻止：返回的分镜未通过来源完整性检查。\n"
            + "\n".join(f"  - {error}" for error in errors[:40])
        )


def _shot_media_name(filename: str, shot_id: str) -> bool:
    stem = filename.rsplit(".", 1)[0]
    return stem == shot_id or stem.startswith(shot_id + "_")


def _drop_shot_media(project_path: str, shot_ids: set[str]) -> None:
    """Remove the keyframe and clip of a shot whose text changed."""
    if not shot_ids:
        return
    for folder in ("keyframes", "clips"):
        directory = os.path.join(project_path, folder)
        if not os.path.isdir(directory):
            continue
        for name in os.listdir(directory):
            if any(_shot_media_name(name, shot_id) for shot_id in shot_ids):
                try:
                    os.remove(os.path.join(directory, name))
                except OSError:
                    continue


def _keep_unchanged_pictures(state: dict, project_path: str, session: dict) -> None:
    """A new analysis drops only the pictures of shots whose text changed.

    Character and prop pictures stay. The first analysis of a project still
    clears everything, because nothing has been reused yet.
    """
    if "reused_shot_ids" not in (session or {}):
        for key in ("2", "3", "4", "5"):
            state.get("done", {}).pop(key, None)
        state.pop("assets", None)
        state.pop("cast_manifest", None)
        state.pop("kf_manifest", None)
        state.pop("movie", None)
        return
    changed = {str(shot_id) for shot_id in (session.get("changed_shot_ids") or [])}
    if not changed:
        return
    _drop_shot_media(project_path, changed)
    kept = [
        item for item in (state.get("kf_manifest") or [])
        if str(item.get("shot") or "") not in changed
    ]
    if kept:
        state["kf_manifest"] = kept
    else:
        state.pop("kf_manifest", None)
    state.pop("movie", None)
    for key in ("3", "4", "5"):
        state.get("done", {}).pop(key, None)


def stage_part(stage: int, requested) -> str:
    """Keep a single-card redo from being widened into a full step."""
    requested = requested if requested in {"cast", "scene", "prop", "kf"} else "all"
    if requested == "cast" and stage != 2:
        return "all"
    if requested == "scene" and stage != 2:
        return "all"
    if requested == "prop" and stage != 2:
        return "all"
    if requested == "kf" and stage != 3:
        return "all"
    return requested


def scene_files_from_manifest(manifest) -> dict:
    """One slot per scene index. A place this run did not draw stays an empty slot."""
    views = ("est", "med", "atm")
    rows = [m for m in (manifest or []) if isinstance(m, dict)]
    if not rows:
        return {k: [] for k in views}
    width = max(int(m.get("scene") or 0) for m in rows)
    files = {k: [""] * max(width, 0) for k in views}
    for m in rows:
        view = m.get("view")
        idx = int(m.get("scene") or 0) - 1
        if view in files and 0 <= idx < len(files[view]):
            files[view][idx] = m.get("file") or ""
    return files


def merge_scene_files(old, fresh) -> dict:
    """A one-place draw replaces only that place and keeps pictures already on the other places."""
    merged = {}
    for view in ("est", "med", "atm"):
        slots = list((old or {}).get(view) or [])
        for i, name in enumerate(list((fresh or {}).get(view) or [])):
            if not name:
                continue
            while len(slots) <= i:
                slots.append("")
            slots[i] = name
        merged[view] = slots
    return merged


def merge_kf_manifest(old, new) -> list:
    """A one-card redo replaces only that shot's entries and keeps the rest."""
    by = {}
    for item in list(old or []) + list(new or []):
        if isinstance(item, dict):
            by[(item.get("shot"), item.get("variant"))] = item
    return list(by.values())


def extract_results(stage: int, outputs: dict, part: str = "all") -> dict:
    """outputs = history[prompt_id]["outputs"]  ->  dict of what the UI should remember."""
    res: dict = {}
    if stage == 1:
        o1, o2, o3 = outputs.get("1", {}), outputs.get("2", {}), outputs.get("3", {})
        analysis = _first_json(o1, "afe_analysis")
        _validate_analysis_payload(analysis or {})
        res["analysis"] = analysis
        res["scenes"] = _first_json(o2, "afe_scenes", [])
        res["props"] = _first_json(o3, "afe_props", [])
        res["reports"] = {"parse": _text(o1), "scenes": _text(o2), "props": _text(o3)}
    elif stage == 2:
        if part == "prop":
            res["props_files"] = [{"name": m.get("name", ""), "file": m["file"]}
                                  for m in sorted(_first_json(outputs.get("5", {}), "afe_manifest", []),
                                                  key=lambda m: m["index"])]
            res["report"] = _text(outputs.get("5", {}))
        elif part != "scene":
            res["cast_manifest"] = _first_json(outputs.get("6", {}), "afe_manifest", [])
            res["report"] = _text(outputs.get("6", {}))
        if part not in {"cast", "prop"}:
            sm = sorted(_first_json(outputs.get("4", {}), "afe_manifest", []), key=lambda m: m["scene"])
            res["scene_files"] = scene_files_from_manifest(sm)
            res["report"] = _text(outputs.get("4", {})) or res.get("report", "")
            if part != "scene":
                res["props_files"] = [{"name": m.get("name", ""), "file": m["file"]}
                                    for m in sorted(_first_json(outputs.get("5", {}), "afe_manifest", []), key=lambda m: m["index"])]
    elif stage == 3:
        o = outputs.get("11", {})
        res["kf_manifest"] = _first_json(o, "afe_manifest", [])
        res["report"] = _text(o)
    elif stage == 4:
        res["report"] = _text(outputs.get("12", {}))
    elif stage == 5:
        o = outputs.get("13", {})
        movie = (o.get("afe_movie") or [""])[0]
        if not movie:
            raise ValueError("没有可合成的分镜视频，请先完成第④步。")
        res["movie"] = movie
        res["report"] = _text(o)
    return res


def _shot_job_label(batch: dict) -> str:
    start = int(batch.get("shot_start") or 0)
    end = int(batch.get("shot_end") or start)
    if start and start == end:
        return f"镜头 {start}"
    return f"第{batch.get('batch_index')}批（镜头{start}-{end}）"


def friendly_error(message: str, node_type: str = "") -> str:
    m = (message or "").strip()
    low = m.lower()
    if "out of memory" in low or "oom" in low:
        return "显存不足。请把「视频分辨率」调低一档，或等其他任务结束后重试。"
    if "requires 'accelerate'" in low or ("accelerate" in low and "pip install" in low):
        return "缺少依赖 accelerate，剧本模型无法加载。请在 RunPod 终端执行：pip install accelerate，然后点击「重试此批」。"
    if "not found" in low and "node" in low:
        return "缺少节点或模型文件。请在 RunPod 终端重新运行部署命令，然后刷新页面。"
    if "no such file" in low or "value_not_in_list" in low:
        return "缺少模型文件。请在 RunPod 终端重新运行部署命令。"
    return (f"{node_type}：" if node_type else "") + (m.splitlines()[0][:300] if m else "未知错误")


# ── API ───────────────────────────────────────────────────────────────────────

_VERSION = None


def code_version() -> str:
    """Short git commit of the installed code, shown in the page header so support can tell at a glance
    whether the Pod runs the latest version."""
    global _VERSION
    if _VERSION is None:
        try:
            import subprocess
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            _VERSION = subprocess.run(["git", "-C", root, "rev-parse", "--short", "HEAD"], capture_output=True,
                                      text=True, timeout=5).stdout.strip() or "未知"
        except Exception:
            _VERSION = "未知"
    return _VERSION


class Api:
    def __init__(self, out_dir, comfy_base, node_classes=None, options=None):
        """out_dir/comfy_base/node_classes: values or zero-arg callables (lazy, ComfyUI starts later)."""
        self._out_dir, self._comfy_base = out_dir, comfy_base
        self._node_classes, self._options = node_classes, options

    # helpers
    def out_dir(self):
        return self._out_dir() if callable(self._out_dir) else self._out_dir

    def comfy(self):
        return self._comfy_base() if callable(self._comfy_base) else self._comfy_base

    def projects_root(self):
        return os.path.join(self.out_dir(), "afe_projects")

    def project_path(self, name: str) -> str:
        return os.path.join(self.projects_root(), safe_project_name(name))

    def state(self, project_path: str) -> dict:
        return read_json(os.path.join(project_path, "ui_state.json"), {}) or {}

    def save_state(self, project_path: str, st: dict) -> None:
        write_json(os.path.join(project_path, "ui_state.json"), st)

    def session_store(self, project_path: str) -> AnalysisSessionStore:
        return AnalysisSessionStore(os.path.join(project_path, "analysis_session"), DEFAULT_BATCH_SIZE)

    def _assembled_analysis(self, session: dict) -> dict:
        cast, shots = apply_people(
            session.get("cast", []), session.get("parsed_shots", []), session.get("script") or "",
        )
        analysis = {
            "schema_version": "afe-analysis-v1", "analysis_status": "complete",
            "session_signature": session["script_signature"],
            "expected_shot_count": session["target_shot_count"],
            "source_manifest": [{k: v for k, v in item.items() if k != "source_text"}
                                for item in session["source_manifest"]],
            "shots": link_shots(shots), "cast": cast,
        }
        _validate_analysis_payload(analysis)
        return analysis

    def _places_from_scene_box(self, project_path: str, state: dict, session: dict | None,
                               store, analysis: dict | None, script: str, settings: dict) -> list | None:
        """Use the places named in the scene box when that box lists their shots.

        A finished analysis that collapsed every shot into one unnamed place is
        rewritten in place. Shots the box does not mention stay as they are.
        """
        if not analysis or not analysis.get("shots"):
            return None
        text = str((settings or {}).get("script_scene") or "").strip()
        places = listed_places(text) or listed_places(script)
        if len(places) < 2:
            return None
        changed = assign_listed_places(analysis["shots"], places)
        records = scene_records(places, analysis["shots"])
        stored = state.get("scenes") or []
        same = [item.get("scene_name") for item in stored] == [item["scene_name"] for item in records]
        if changed:
            write_json(os.path.join(project_path, "analysis.json"), analysis)
            if session and session.get("parsed_shots"):
                assign_listed_places(session["parsed_shots"], places)
                store.save(session)
        if changed or not same:
            state["scenes"] = records
            self.save_state(project_path, state)
        return records

    def _retarget_published_signature(self, project_path: str, old_signature: str, new_signature: str) -> None:
        """Point an already published analysis at a signature that only gained the storyboard."""
        if not old_signature or not new_signature or old_signature == new_signature:
            return
        path = os.path.join(project_path, "analysis.json")
        published = read_json(path, {}) or {}
        if published.get("session_signature") != old_signature:
            return
        published["session_signature"] = new_signature
        write_json(path, published)

    def _publish_completed_session(self, project_path: str, session: dict) -> dict:
        """Repair the final publish window after a process or ComfyUI restart."""
        if session.get("analysis_status") != "complete":
            raise ValueError("分析会话尚未完成全部批次。")
        path = os.path.join(project_path, "analysis.json")
        published = read_json(path, {}) or {}
        if published.get("session_signature") == session.get("script_signature"):
            _validate_analysis_payload(published)
            return published
        analysis = self._assembled_analysis(session)
        write_json(path, analysis)
        return analysis

    def analysis_status(self, project_path: str) -> dict:
        store = self.session_store(project_path)
        state = store.status()
        publication_error = None
        if state and state.get("analysis_status") == "complete":
            try:
                self._publish_completed_session(project_path, state)
            except (ValueError, KeyError, TypeError) as exc:
                publication_error = str(exc)
        if not state:
            return {"analysis_status": "none", "completed_shot_count": 0}
        return {
            "analysis_status": state.get("analysis_status", "partial"),
            "target_shot_count": state.get("target_shot_count", 0),
            "script_signature": state.get("script_signature"),
            "batch_size": state.get("batch_size", DEFAULT_BATCH_SIZE),
            "total_batches": state.get("total_batches", 0),
            "current_batch": state.get("current_batch"),
            "completed_batches": state.get("completed_batches", []),
            "failed_batches": state.get("failed_batches", []),
            "batches": state.get("batches", []),
            "completed_shot_count": state.get("completed_shot_count", 0),
            "error": next((b.get("error") for b in state.get("batches", []) if b.get("status") == "failed"), None),
            "publication_error": publication_error,
        }

    async def prompt_is_known(self, prompt_id: str) -> bool:
        """Check history and queue before re-submitting a persisted batch."""
        if not prompt_id:
            return False
        try:
            async with ClientSession(timeout=ClientTimeout(total=5)) as sess:
                async with sess.get(f"{self.comfy()}/history/{quote(str(prompt_id))}") as response:
                    history = await response.json(content_type=None)
                if isinstance(history, dict) and prompt_id in history:
                    return True
                async with sess.get(f"{self.comfy()}/queue") as response:
                    queue = await response.json(content_type=None)
                return prompt_id in json.dumps(queue, ensure_ascii=False)
        except Exception:
            return False

    async def cancel_prompt(self, prompt_id: str) -> None:
        """Cancel only the persisted analysis prompt, never another project job."""
        if not prompt_id:
            return
        async with ClientSession(timeout=ClientTimeout(total=10)) as sess:
            async with sess.get(f"{self.comfy()}/queue") as response:
                queue = await response.json(content_type=None)
            pending = {str(item[1]) for item in (queue.get("queue_pending") or [])
                       if isinstance(item, (list, tuple)) and len(item) > 1}
            running = {str(item[1]) for item in (queue.get("queue_running") or [])
                       if isinstance(item, (list, tuple)) and len(item) > 1}
            if str(prompt_id) in pending:
                async with sess.post(f"{self.comfy()}/queue", json={"delete": [prompt_id]}) as response:
                    if response.status >= 400:
                        raise RuntimeError(f"删除排队任务失败（HTTP {response.status}）")
            elif str(prompt_id) in running:
                async with sess.post(f"{self.comfy()}/interrupt", json={"prompt_id": prompt_id}) as response:
                    if response.status >= 400:
                        raise RuntimeError(f"中断当前分析任务失败（HTTP {response.status}）")

    def project_view(self, name: str) -> dict:
        pp = self.project_path(name)
        pname = safe_project_name(name)
        st = self.state(pp)
        settings = st.get("settings") or {}
        script = job_script(settings)
        target_count = film_shot_count(
            script,
            int(settings.get("duration", 180) or 180),
            int(settings.get("seconds_per_shot", 5) or 5),
        )
        board = settings.get("script_board") or ""
        store = self.session_store(pp)
        session = store.load()
        if session:
            signed = session.get("script_signature")
            session = store.adopt_customer_board(
                session, script, target_count,
                int(settings.get("seconds_per_shot", 5) or 5),
                settings.get("episode", ""), board,
            )
            if session.get("script_signature") != signed:
                self._retarget_published_signature(pp, signed, session.get("script_signature"))
        if session and session.get("analysis_status") == "complete":
            try:
                self._publish_completed_session(pp, session)
            except (ValueError, KeyError, TypeError):
                logger.exception("Unable to republish completed analysis session")
        analysis = read_json(os.path.join(pp, "analysis.json"))
        expected_signature = script_signature(
            script, target_count,
            int(settings.get("seconds_per_shot", 5)), settings.get("episode", ""),
            customer_board=settings.get("script_board") or "",
        )
        # A previous analysis file is retained on purpose, but it must never be
        # presented as the current script while a resumable session is partial
        # or its signature differs from the current settings.
        analysis_current = bool(analysis)
        if session:
            analysis_current = bool(
                analysis and session.get("analysis_status") == "complete"
                and analysis.get("session_signature") == session.get("script_signature")
                and session.get("script_signature") == expected_signature
            )
        elif analysis and analysis.get("session_signature"):
            analysis_current = analysis.get("session_signature") == expected_signature
        current_analysis = analysis if analysis_current else None
        if current_analysis:
            cast, shots = apply_people(
                current_analysis.get("cast") or [], current_analysis.get("shots") or [], script,
            )
            current_analysis = dict(current_analysis, cast=cast, shots=shots)
        stale_analysis = bool(analysis) and not analysis_current
        place_scenes = self._places_from_scene_box(pp, st, session, store, analysis, script, settings) if analysis_current else None
        scenes = place_scenes if place_scenes is not None else (st.get("scenes", []) if analysis_current else [])
        props = st.get("props", []) if analysis_current else []
        catalog = parse_catalog((settings or {}).get("asset_catalog"))
        if current_analysis:
            current_analysis = dict(current_analysis, cast=merge_cast(current_analysis.get("cast") or [], catalog))
        scenes = merge_scenes(scenes, catalog)
        props = merge_props(props, catalog)
        assets = st.get("assets") if analysis_current else None
        if assets:
            assets = {"scene_images": {k: [file_url(pname, f, pp) if f else "" for f in files]
                                       for k, files in assets.get("scene_files", {}).items()},
                      "props_images": [{"url": file_url(pname, p["file"], pp), "name": p.get("name", "")}
                                       for p in assets.get("props_files", [])]}
        view = {"project": pname, "settings": graphs.merged(st.get("settings")),
                "done": st.get("done", {}) if analysis_current else {},
                "has_analysis": bool(current_analysis), "analysis": None, "assets": assets,
                "stale_analysis": stale_analysis,
                "stale_analysis_message": "检测到旧剧本分析，已隐藏；请继续当前剧本的分批分析。" if stale_analysis else "",
                "analysis_progress": self.analysis_status(pp),
                "kf_manifest": st.get("kf_manifest", []) if analysis_current else [],
                "reports": st.get("reports", {}) if analysis_current else {},
                "used": st.get("used", {}),
                "keyframes": {}, "clips": {}, "kf_used": {}, "movie": None}
        if current_analysis:
            linked = apply_shot_assets(link_shots(current_analysis.get("shots", [])), settings or {})
            view["analysis"] = {
                "shots": [{"id": s.get("shot_id"), "scene": s.get("scene_name"),
                           "continuity": s.get("continuity"), "continuity_from": s.get("continuity_from"),
                           "continuity_note": s.get("continuity_note"),
                           "continuity_prompt": s.get("continuity_prompt"),
                           "scene_id": s.get("scene_id"), "section_type": s.get("section_type"),
                           "scene_occurrence_id": s.get("scene_occurrence_id"),
                           "chars": s.get("character_names", []), "dialogue": s.get("dialogue"),
                           "duration": s.get("duration_seconds"), "type": s.get("shot_type"),
                           "camera_motion": s.get("camera_motion"), "camera_angle": s.get("camera_angle"),
                           "pace": s.get("pace"), "expression": s.get("facial_expression") or s.get("emotion"),
                           "micro_expression": s.get("micro_expression"), "action_start": s.get("action_start"),
                           "action_process": s.get("action_process") or s.get("business"), "action_end": s.get("action_end"),
                           "props": s.get("props_list", []), "prop_interactions": s.get("prop_interactions", []),
                           "environment": s.get("environment") or s.get("scene_environment_en"),
                           "lighting": s.get("lighting"), "time_of_day": s.get("time_of_day", ""),
                           "weather": s.get("weather", ""),
                           "desc": s.get("shot_description") or s.get("action") or "",
                           "view": s.get("scene_view") or 0,
                           "picked": bool(s.get("_picked"))}
                          for s in linked],
                "cast": [{"name": c.get("name"), "role": c.get("role_type"), "gender": c.get("gender"),
                          "look": c.get("appearance_en")} for c in current_analysis.get("cast", [])],
                "scenes": scenes, "props": props,
            }
        view["refs"] = self.refs_view(pname, pp, current_analysis, scenes, props)
        view["ref_sig"] = self.ref_sig(pp) if analysis_current else ""
        view["ref_entities"] = self.ref_entity_sigs(pp, current_analysis, scenes, props)
        kd = os.path.join(pp, "keyframes")
        if analysis_current and os.path.isdir(kd):
            for f in os.listdir(kd):
                if f.endswith(".png") and not re.search(r"_v\d+_[0-9a-f]{8}\.png$", f):
                    view["keyframes"][f[:-4]] = file_url(pname, f"keyframes/{f}", pp)
                if f.endswith(".json"):
                    used = read_used(os.path.join(kd, f))
                    if used:
                        view["kf_used"][f[:-5]] = used
        cd = os.path.join(pp, "clips")
        if analysis_current and os.path.isdir(cd):
            for f in os.listdir(cd):
                if f.endswith(".mp4"):
                    view["clips"][f[:-4]] = file_url(pname, f"clips/{f}", pp)
        if analysis_current and st.get("movie") and os.path.exists(os.path.join(pp, st["movie"])):
            view["movie"] = {"file": st["movie"], "url": file_url(pname, st["movie"], pp)}
        return view

    def _cast_images_for_people(self, name: str, manifest: list, cast: list, script: str) -> list:
        """Show a roster-code picture on that person's card."""
        images = self.cast_images(name, manifest)
        roster = roster_map(script)
        index = {person.get("name"): position + 1 for position, person in enumerate(cast or [])}
        remapped = []
        for image in images:
            person = person_name(image.get("name") or "", roster)
            slot = index.get(person)
            if not slot:
                continue
            remapped.append(dict(image, char=slot, name=person))
        return remapped

    def cast_images(self, name: str, manifest: list) -> list:
        pp, pname = self.project_path(name), safe_project_name(name)
        return [dict(m, url=file_url(pname, m["file"], pp)) for m in manifest
                if os.path.exists(os.path.join(pp, m["file"]))]

    # reference pictures uploaded by the user ------------------------------------------------
    def ref_sig(self, pp: str) -> str:
        return ref_digest(pp)

    def ref_entity_sigs(self, pp: str, analysis: dict | None, scenes: list, props: list) -> dict:
        """Return stable per-asset signatures so callers can invalidate only dependent shots."""
        names = {
            "cast": [c.get("name") for c in (analysis or {}).get("cast", [])],
            "scene": [s.get("scene_name") for s in scenes or []],
            "prop": [p.get("name") for p in props or []],
        }
        result = {}
        for kind, entities in names.items():
            for name in entities:
                if not name:
                    continue
                path = os.path.join(pp, "refs", ref_filename(kind, name))
                key = f"{kind}:{name}"
                if os.path.isfile(path):
                    with open(path, "rb") as fh:
                        result[key] = hashlib.md5(fh.read()).hexdigest()[:12]
                else:
                    result[key] = ""
        return result

    def refs_view(self, pname: str, pp: str, analysis: dict | None, scenes: list, props: list) -> dict:
        out = {"cast": {}, "scene": {}, "prop": {}}
        names = {"cast": [c.get("name") for c in (analysis or {}).get("cast", [])],
                 "scene": [s.get("scene_name") for s in scenes or []],
                 "prop": [p.get("name") for p in props or []]}
        for kind, lst in names.items():
            for name in lst:
                if name and os.path.exists(os.path.join(pp, "refs", ref_filename(kind, name))):
                    out[kind][name] = file_url(pname, f"refs/{ref_filename(kind, name)}", pp)
        return out

    async def upload_ref(self, request):
        q = request.query
        kind, name = q.get("kind", ""), (q.get("name") or "").strip()
        if kind not in REF_KINDS or not name:
            return web.json_response({"error": "缺少参数。"}, status=400)
        content_length = request.content_length
        if content_length is not None and content_length > MAX_REF_UPLOAD_BYTES:
            return web.json_response({"error": "图片文件过大，最大支持 20 MB。"}, status=413)
        chunks = []
        total = 0
        while True:
            chunk = await request.content.read(min(64 * 1024, MAX_REF_UPLOAD_BYTES - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_REF_UPLOAD_BYTES:
                return web.json_response({"error": "图片文件过大，最大支持 20 MB。"}, status=413)
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            return web.json_response({"error": "上传文件为空。"}, status=400)
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(data))
            if (im.width > MAX_REF_DIMENSION or im.height > MAX_REF_DIMENSION
                    or im.width * im.height > MAX_REF_PIXELS):
                return web.json_response({"error": "图片尺寸过大，最大支持 8192 像素边长和 2500 万像素。"}, status=413)
            im.load()
            im = im.convert("RGB")
            im.thumbnail((2048, 2048))
        except Exception:
            return web.json_response({"error": "这个文件不是可用的图片，请换成 JPG 或 PNG。"}, status=400)
        pp = self.project_path(q.get("project", "afe_project"))
        os.makedirs(os.path.join(pp, "refs"), exist_ok=True)
        im.save(os.path.join(pp, "refs", ref_filename(kind, name)), "PNG")
        return web.json_response({"ok": True})

    async def delete_ref(self, request):
        body = await request.json()
        kind, name = body.get("kind", ""), (body.get("name") or "").strip()
        if kind not in REF_KINDS or not name:
            return web.json_response({"error": "缺少参数。"}, status=400)
        path = os.path.join(self.project_path(body.get("project", "afe_project")), "refs", ref_filename(kind, name))
        if os.path.exists(path):
            os.remove(path)
        return web.json_response({"ok": True})

    # handlers
    async def index(self, request):
        return web.FileResponse(os.path.join(STATIC_DIR, "index.html"), headers=MIME_NO_CACHE)

    async def static(self, request):
        name = request.match_info["name"]
        path = os.path.join(STATIC_DIR, name)
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+", name) or not os.path.isfile(path):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers=MIME_NO_CACHE)

    async def options(self, request):
        opts = self._options() if callable(self._options) else (self._options or {})
        root = self.projects_root()
        projects = sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d))) if os.path.isdir(root) else []
        return web.json_response({**opts, "projects": projects, "defaults": graphs.DEFAULTS,
                                  "stage_names": graphs.STAGE_NAMES, "version": code_version()})

    async def get_project(self, request):
        view = self.project_view(request.query.get("name", "afe_project"))
        st = self.state(self.project_path(view["project"]))
        if view.get("has_analysis"):
            view["cast_images"] = self._cast_images_for_people(
                view["project"], st.get("cast_manifest", []),
                (view.get("analysis") or {}).get("cast") or [],
                job_script((st.get("settings") or {})),
            )
            view["kf_images"] = self.cast_images(view["project"], st.get("kf_manifest", []))
        else:
            view["cast_images"], view["kf_images"] = [], []
        return web.json_response(view)

    async def save_settings(self, request):
        body = await request.json()
        pp = self.project_path(body.get("project", "afe_project"))
        st = self.state(pp)
        st["settings"] = graphs.merged({**(st.get("settings") or {}), **(body.get("settings") or {})})
        self.save_state(pp, st)
        return web.json_response({"ok": True})

    async def run(self, request):
        body = await request.json()
        stage = int(body.get("stage", 0))
        project = safe_project_name(body.get("project", "afe_project"))
        pp = self.project_path(project)
        st = self.state(pp)
        st["settings"] = graphs.merged({**(st.get("settings") or {}), **(body.get("settings") or {})})
        s = st["settings"]
        script = job_script(s)
        board = s.get("script_board") or ""
        if stage == 1 and not script.strip():
            return web.json_response({"error": "请先写入剧情、拍摄、场景或道具。客户写好的分镜贴在「分镜」里。"}, status=400)
        batch = None
        session_store = None
        target_count = film_shot_count(
            script, s.get("duration", 180), s.get("seconds_per_shot", 5)
        )
        if stage == 1:
            session_store = self.session_store(pp)
            try:
                session = session_store.ensure(
                    script=script, target_shot_count=target_count,
                    seconds_per_shot=int(s["seconds_per_shot"]),
                    episode_format=s.get("episode", ""), scene_map=_build_scene_map(script),
                    customer_board=board,
                )
            except ValueError as exc:
                return web.json_response({"error": str(exc)}, status=400)
            existing = next((item for item in session.get("batches", [])
                             if item.get("status") == "running"), None)
            if existing:
                # A claim is persisted before the HTTP request reaches ComfyUI.
                # Never turn that reservation into a second prompt while the
                # first request is still attaching its prompt id.
                if not existing.get("prompt_id"):
                    return web.json_response({"ok": True, "submission_pending": True,
                                              "batch": existing, "session": self.analysis_status(pp)},
                                             status=202)
                if await self.prompt_is_known(existing.get("prompt_id", "")):
                    return web.json_response({"prompt_id": existing.get("prompt_id"),
                                              "batch": existing, "session": self.analysis_status(pp),
                                              "labels": {"1": _shot_job_label(existing)}})
                # A running prompt absent from both history and queue is
                # conservatively retryable after a ComfyUI/browser restart.
                session_store.recover_orphaned_running()
                session = session_store.load()
            batch = reclaim_failed_analysis_batch(session_store, session_store.claim_next())
            if batch.get("status") == "complete":
                return web.json_response({"ok": True, "complete": True,
                                          "session": self.analysis_status(pp)})
            if batch.get("status") == "failed":
                return web.json_response({"error": f"{_shot_job_label(batch)}失败，请先重试这一条。",
                                          "session": self.analysis_status(pp)}, status=409)
            if not batch.get("claimed"):
                return web.json_response({"ok": True, "submission_pending": True,
                                          "batch": batch, "session": self.analysis_status(pp)}, status=202)
            source_ranges = {
                str(item.get("source_block_id")): set(item.get("unit_ids", []))
                for item in batch.get("source_unit_ranges", [])
            }
            context_only_blocks = {
                str(item.get("source_block_id"))
                for item in session.get("source_manifest", [])
                if item.get("context_only")
            }
            scene_subset = []
            for scene in session.get("scene_map", []):
                # Keep shot provenance limited to this batch, but retain the
                # complete ordered screenplay for the place-only environment
                # pass. Repeated occurrences of one physical scene can carry
                # lighting and set facts from an earlier occurrence.
                environment_source_text = "\n".join(
                    str(source_block.get("source_text", ""))
                    for _, source_block in _ordered_scene_blocks([scene])
                    if str(source_block.get("source_text", "")).strip()
                ) or str(scene.get("source_text", ""))
                blocks = []
                for source_block in scene.get("source_blocks", []):
                    block_id = str(source_block.get("source_block_id"))
                    if block_id not in source_ranges and block_id not in context_only_blocks:
                        continue
                    block = dict(source_block)
                    if block_id in context_only_blocks:
                        block["batch_context_only"] = True
                        units = _source_units_with_offsets(block.get("source_text", ""))
                        block["prompt_source_text"] = "\n".join(unit["text"] for unit in units)
                        block["batch_unit_ids"] = []
                    else:
                        source_range = next(
                            (item for item in batch.get("source_unit_ranges", [])
                             if str(item.get("source_block_id")) == block_id),
                            {},
                        )
                        block["batch_unit_ids"] = sorted(source_ranges[block_id])
                        # Generic scripts may use refined punctuation fragments
                        # whose IDs cannot be reconstructed from the raw block
                        # alone. Carry the persisted offsets into the parser.
                        block["batch_units"] = [
                            dict(unit) for unit in source_range.get("units", [])
                            if str(unit.get("unit_id")) in source_ranges[block_id]
                        ]
                        units = [dict(unit) for unit in source_range.get("units", [])]
                        if not units:
                            units = _source_units_with_offsets(block.get("source_text", ""))
                        manifest_context = []
                        for manifest_item in session.get("source_manifest", []):
                            if str(manifest_item.get("source_block_id")) != block_id:
                                continue
                            manifest_context = [
                                str(unit.get("text") or "").strip()
                                for unit in manifest_item.get("context_units") or []
                                if str(unit.get("text") or "").strip()
                            ]
                            break
                        block["prompt_source_text"] = "\n".join(
                            manifest_context
                            + [unit["text"] for unit in units if unit.get("is_context")]
                            + [unit["text"] for unit in units
                               if unit["unit_id"] in source_ranges[block_id]]
                        )
                    blocks.append(block)
                if blocks:
                    item = dict(scene)
                    item["source_blocks"] = blocks
                    item["source_text"] = "\n".join(b.get("prompt_source_text", "") for b in blocks)
                    item["environment_source_text"] = environment_source_text
                    scene_subset.append(item)
            ordered_blocks = _ordered_scene_blocks(scene_subset)
            scene_order = {}
            for position, (scene, _block) in enumerate(ordered_blocks):
                scene_order.setdefault(id(scene), position)
            for scene in scene_subset:
                scene["source_blocks"] = sorted(
                    scene.get("source_blocks", []),
                    key=lambda block: (int(block.get("source_order", 10**9)),
                                       str(block.get("source_block_id", ""))),
                )
                scene["source_text"] = "\n".join(
                    block.get("prompt_source_text", block.get("source_text", ""))
                    for block in scene["source_blocks"]
                )
            scene_subset.sort(key=lambda scene: scene_order.get(id(scene), 10**9))
            completed_before = sum(
                int(item.get("shot_end", 0)) - int(item.get("shot_start", 0)) + 1
                for item in session.get("batches", [])
                if item.get("status") == "completed"
            )
            batch["context_json"] = json.dumps({
                "scene_map": scene_subset,
                "batch_metadata": {
                    "batch_index": int(batch["batch_index"]),
                    "total_batches": int(session.get("total_batches", 0)),
                    "completed_shot_count_before": completed_before,
                    "target_shot_count": int(session.get("target_shot_count", target_count)),
                },
            }, ensure_ascii=False)
        if stage >= 2:
            current_session = self.session_store(pp).load()
            if current_session:
                signed = current_session.get("script_signature")
                current_session = self.session_store(pp).adopt_customer_board(
                    current_session, script, target_count,
                    int(s.get("seconds_per_shot", 5)), s.get("episode", ""), board,
                )
                if current_session.get("script_signature") != signed:
                    self._retarget_published_signature(pp, signed, current_session.get("script_signature"))
                expected_signature = script_signature(
                    script, target_count,
                    int(s.get("seconds_per_shot", 5)), s.get("episode", ""),
                    customer_board=board,
                )
                if current_session.get("script_signature") != expected_signature:
                    return web.json_response({"error": "剧本已改变，请先完成当前剧本的分批分析。"}, status=400)
                if current_session.get("analysis_status") != "complete":
                    return web.json_response({"error": "请先完成第 ① 步「分析剧本」的全部批次。"}, status=400)
                try:
                    self._publish_completed_session(pp, current_session)
                except (ValueError, KeyError, TypeError) as exc:
                    return web.json_response({"error": f"完整分析尚未发布：{exc}"}, status=409)
                published = read_json(os.path.join(pp, "analysis.json"), {}) or {}
                if published.get("session_signature") != current_session.get("script_signature"):
                    return web.json_response({"error": "当前剧本尚未发布匹配的完整分析结果。"}, status=409)
            else:
                # A leftover analysis.json is retained for recovery and audit,
                # but it is not proof that this project has a current,
                # resumable session.  Downstream stages require the durable
                # session gate above; never fall back to file existence.
                return web.json_response({"error": "请先完成第 ① 步「分析剧本」，并保留可恢复的分析会话。"}, status=400)
        if stage == 4:
            waiting = video_needs_current_assets(st, self.ref_sig(pp))
            if waiting:
                return web.json_response({"error": waiting}, status=400)
        os.makedirs(pp, exist_ok=True)
        st.setdefault("run_settings", {})[str(stage)] = {**{k: s.get(k, "") for k in USED_KEYS},
                                                         "refs": self.ref_sig(pp),
                                                         "ref_entities": self.ref_entity_sigs(pp, read_json(os.path.join(pp, "analysis.json"), {}),
                                                                                               st.get("scenes", []), st.get("props", []))}
        self.save_state(pp, st)

        part = stage_part(stage, body.get("part"))
        only_shot = str(body.get("only_shot") or "").strip() if part == "kf" else ""
        if part == "kf" and not only_shot:
            return web.json_response({"error": "没有指定要重画的分镜。请在某一张首帧上点「重画」。"}, status=400)
        prompt, labels = graphs.build_prompt(stage, project, s, pp, part, batch=batch, only_shot=only_shot)
        classes = self._node_classes() if callable(self._node_classes) else self._node_classes
        if classes:
            problems = graphs.validate_prompt(prompt, classes)
            if problems:
                logger.error("AFE UI prompt invalid: %s", problems)
                if stage == 1 and session_store and batch:
                    session_store.fail_batch(batch["batch_index"], "内部流程配置有误：" + "; ".join(problems[:6]),
                                              claim_token=batch.get("claim_token"),
                                              prompt_id=batch.get("prompt_id"))
                return web.json_response({"error": "内部流程配置有误，请把下面的信息发给技术支持：\n" + "\n".join(problems[:6])}, status=500)
        payload = {"prompt": prompt, "client_id": body.get("client_id", "afe-ui")}
        try:
            async with ClientSession(timeout=ClientTimeout(total=30)) as sess:
                async with sess.post(f"{self.comfy()}/prompt", json=payload) as r:
                    data = await r.json(content_type=None)
                    if r.status != 200:
                        detail = json.dumps(data, ensure_ascii=False)[:600]
                        if stage == 1 and session_store and batch:
                            session_store.fail_batch(batch["batch_index"], friendly_error(detail),
                                                      claim_token=batch.get("claim_token"),
                                                      prompt_id=batch.get("prompt_id"))
                        return web.json_response({"error": friendly_error(detail), "details": detail}, status=400)
        except Exception as e:
            if stage == 1 and session_store and batch:
                session_store.fail_batch(batch["batch_index"], f"无法连接 ComfyUI：{e}",
                                          claim_token=batch.get("claim_token"),
                                          prompt_id=batch.get("prompt_id"))
            return web.json_response({"error": f"无法连接 ComfyUI：{e}"}, status=502)
        if stage == 1 and session_store and batch:
            try:
                session_store.set_prompt(batch["batch_index"], data.get("prompt_id", ""),
                                         batch.get("claim_token"))
            except ValueError as exc:
                # The claim was cancelled or superseded while ComfyUI accepted
                # the request. Do not associate this prompt with a new batch.
                try:
                    await self.cancel_prompt(data.get("prompt_id", ""))
                except Exception:
                    logger.warning("Unable to cancel superseded analysis prompt", exc_info=True)
                return web.json_response({"error": str(exc),
                                          "session": self.analysis_status(pp)}, status=409)
            st["analysis_run"] = {"batch_index": batch["batch_index"], "prompt_id": data.get("prompt_id", "")}
            self.save_state(pp, st)
        return web.json_response({"prompt_id": data.get("prompt_id"), "labels": labels,
                                  "batch": batch, "session": self.analysis_status(pp)})

    async def collect(self, request):
        body = await request.json()
        stage = int(body["stage"])
        part = stage_part(stage, body.get("part"))
        project = safe_project_name(body.get("project", "afe_project"))
        pp = self.project_path(project)
        pid = body["prompt_id"]
        session_store = self.session_store(pp) if stage == 1 else None
        session = session_store.load() if session_store else None
        if stage == 1 and session:
            current_batch = next((item for item in session.get("batches", [])
                                  if item.get("status") == "running"), None)
            if not current_batch or current_batch.get("prompt_id") != pid:
                return web.json_response({"ok": False,
                                          "error": "该分析任务已过期或已被取消，未修改当前批次。",
                                          "expired_task": True,
                                          "session": self.analysis_status(pp)}, status=409)
        entry = None
        async with ClientSession(timeout=ClientTimeout(total=30)) as sess:
            for _ in range(20):
                async with sess.get(f"{self.comfy()}/history/{pid}") as r:
                    hist = await r.json(content_type=None)
                if pid in hist:
                    entry = hist[pid]
                    break
                await asyncio.sleep(0.5)
        if entry is None:
            return web.json_response({"ok": False, "error": "没有找到运行结果，请重试。"}, status=404)

        status = entry.get("status", {})
        if any(m and m[0] == "execution_interrupted" for m in status.get("messages", [])):
            if stage == 1 and session_store and session:
                current_batch = next((item for item in session.get("batches", [])
                                      if item.get("status") == "running" and item.get("prompt_id") == pid), None)
                if current_batch:
                    session_store.cancel(batch_index=current_batch["batch_index"], prompt_id=pid)
            return web.json_response({"ok": False, "cancelled": True, "error": "已取消。已完成的批次都保留着，继续分析会从未完成批次开始。",
                                      "session": self.analysis_status(pp)})
        if status.get("status_str") == "error":
            err = next((m[1] for m in status.get("messages", []) if m and m[0] == "execution_error"), {})
            message = friendly_error(err.get("exception_message", ""), err.get("node_type", ""))
            if stage == 1:
                session = self.session_store(pp).load()
                if session:
                    current_batch = next((item for item in session.get("batches", [])
                                          if item.get("status") == "running"
                                          and str(item.get("prompt_id") or "") == str(pid)), None)
                    if current_batch:
                        self.session_store(pp).fail_batch(current_batch["batch_index"], message,
                                                          claim_token=current_batch.get("claim_token"),
                                                          prompt_id=pid)
            return web.json_response({"ok": False, "error": message, "details": err.get("exception_message", "")[:800],
                                      "session": self.analysis_status(pp)})
        outputs = entry.get("outputs", {})
        if stage == 1:
            try:
                raw_analysis = _first_json(outputs.get("1", {}), "afe_analysis") or {}
                store = self.session_store(pp)
                session = store.load()
                if not session:
                    raise ValueError("分析结果必须来自已持久化的分批会话，请从网页第 ① 步开始分析。")
                # The prompt-matched batch is authoritative.  analysis_run is
                # only a UI cache and can lag behind after a restart.
                current_batch = next((item for item in session.get("batches", [])
                                      if item.get("status") == "running"
                                      and str(item.get("prompt_id") or "") == str(pid)), None)
                if not current_batch:
                    raise ValueError("该分析任务已过期或已被取消，未保存其结果。")
                batch_index = int(current_batch["batch_index"])
                store.commit_batch(batch_index, raw_analysis,
                                   claim_token=current_batch.get("claim_token"),
                                   prompt_id=pid)
                session = store.status()
                ui_state = self.state(pp)
                if (ui_state.get("analysis_run") or {}).get("prompt_id") == pid:
                    ui_state.pop("analysis_run", None)
                ui_state["analysis_progress"] = session
                self.save_state(pp, ui_state)
                if session.get("analysis_status") != "complete":
                    return web.json_response({"ok": True, "partial": True,
                                              "session": self.analysis_status(pp)})
                analysis = self._publish_completed_session(pp, session)
                scenes = []
                for shot in session.get("parsed_shots", []):
                    scene_id = shot.get("scene_id")
                    if scene_id and not any(item.get("scene_id") == scene_id for item in scenes):
                        scenes.append({"scene_id": scene_id,
                                       "scene_name": shot.get("scene_name", scene_id),
                                       "scene_name_en": shot.get("scene_name_en", ""),
                                       "shot_appearances": [],
                                       "environment_prompt_en": shot.get("scene_environment_en", "")})
                if not scenes:
                    scenes = [{"scene_id": scene.get("scene_id"),
                               "scene_name": scene.get("sample_header", scene.get("scene_id", "")),
                               "scene_name_en": scene.get("sample_header", ""),
                               "shot_appearances": [], "environment_prompt_en": ""}
                              for scene in session.get("scene_map", [])]
                props = []
                for shot in session.get("parsed_shots", []):
                    for name in shot.get("props_list", []) or []:
                        if name and not any(p.get("name") == name for p in props):
                            props.append({"name": name, "shot_appearances": []})
                res = {"analysis": analysis, "scenes": scenes, "props": props,
                       "reports": {"parse": "✅ 所有分析批次已完成"}}
            except (ValueError, KeyError, TypeError) as exc:
                session = self.session_store(pp).load()
                if session:
                    current_batch = next((item for item in session.get("batches", [])
                                          if item.get("status") == "running"
                                          and str(item.get("prompt_id") or "") == str(pid)), None)
                    if current_batch:
                        self.session_store(pp).fail_batch(current_batch["batch_index"], str(exc),
                                                          claim_token=current_batch.get("claim_token"),
                                                          prompt_id=pid)
                return web.json_response({"ok": False, "error": str(exc),
                                          "session": self.analysis_status(pp)})
        else:
            try:
                res = extract_results(stage, entry.get("outputs", {}), part)
            except ValueError as e:
                return web.json_response({"ok": False, "error": str(e)})

        st = self.state(pp)
        st.setdefault("done", {})[str(stage)] = int(time.time())
        if part not in {"cast", "scene", "prop", "kf"}:
            st.setdefault("used", {})[str(stage)] = (st.get("run_settings") or {}).get(str(stage), {})
        if stage == 1:
            write_json(os.path.join(pp, "analysis.json"), res["analysis"])
            st["scenes"], st["props"], st["reports"] = res["scenes"], res["props"], res["reports"]
            _keep_unchanged_pictures(st, pp, session)
        elif stage == 2:
            if part == "prop":
                assets = dict(st.get("assets") or {})
                if "props_files" in res:
                    assets["props_files"] = res["props_files"]
                st["assets"] = assets
            elif part != "cast":
                assets = dict(st.get("assets") or {})
                fresh = res["scene_files"]
                if part == "scene":
                    fresh = merge_scene_files(assets.get("scene_files"), fresh)
                assets["scene_files"] = fresh
                if "props_files" in res:
                    assets["props_files"] = res["props_files"]
                st["assets"] = assets
            if "cast_manifest" in res:
                st["cast_manifest"] = res["cast_manifest"]
        elif stage == 3:
            fresh = res["kf_manifest"]
            if part == "kf":
                fresh = merge_kf_manifest(st.get("kf_manifest") or [], fresh)
            st["kf_manifest"] = fresh
            st.setdefault("reports", {})["keyframes"] = res["report"]
        elif stage == 4:
            st.setdefault("reports", {})["video"] = res["report"]
        elif stage == 5:
            st["movie"] = res["movie"]
            st.setdefault("reports", {})["movie"] = res["report"]
        self.save_state(pp, st)
        return web.json_response({"ok": True})

    async def analysis_status_api(self, request):
        project = safe_project_name(request.query.get("name", "afe_project"))
        return web.json_response(self.analysis_status(self.project_path(project)))

    async def recover_analysis(self, request):
        """Reconcile one persisted parser prompt after a browser/ComfyUI restart."""
        body = await request.json()
        project = safe_project_name(body.get("project", "afe_project"))
        store = self.session_store(self.project_path(project))
        state = store.load()
        prompt_id = str(body.get("prompt_id") or "")
        running = next((b for b in (state or {}).get("batches", [])
                        if b.get("status") == "running"), None)
        if not running or str(running.get("prompt_id") or "") != prompt_id:
            return web.json_response({"ok": True, "running": False,
                                      "session": self.analysis_status(self.project_path(project))})
        if await self.prompt_is_known(prompt_id):
            return web.json_response({"ok": True, "running": True,
                                      "session": self.analysis_status(self.project_path(project))})
        # No history or queue entry means ComfyUI lost this prompt. Release only
        # this persisted batch; the next Continue/Retry request will claim it.
        store.recover_orphaned_running()
        return web.json_response({"ok": True, "recovered": True,
                                  "session": self.analysis_status(self.project_path(project))})

    async def retry_analysis_batch(self, request):
        body = await request.json()
        project = safe_project_name(body.get("project", "afe_project"))
        try:
            state = self.session_store(self.project_path(project)).retry(int(body.get("batch_index")))
            return web.json_response({"ok": True, "session": self.analysis_status(self.project_path(project))})
        except (ValueError, TypeError, KeyError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def cancel(self, request):
        body = await request.json() if request.can_read_body else {}
        project = safe_project_name(body.get("project", "afe_project"))
        store = self.session_store(self.project_path(project))
        state = store.load()
        active = next((b for b in (state or {}).get("batches", []) if b.get("status") == "running"), None)
        stage = int(body.get("stage") or 1)
        if not active:
            if stage == 1 or not body.get("prompt_id"):
                return web.json_response({"ok": False, "error": "当前没有可取消的分析任务。",
                                          "session": self.analysis_status(self.project_path(project))}, status=409)
            try:
                await self.cancel_prompt(str(body["prompt_id"]))
            except Exception as exc:
                return web.json_response({"ok": False, "error": f"取消任务失败：{exc}"}, status=502)
            return web.json_response({"ok": True, "session": self.analysis_status(self.project_path(project))})
        requested_prompt_id = str(body.get("prompt_id") or "")
        active_prompt_id = str(active.get("prompt_id") or "")
        if not active_prompt_id:
            # The claim is already durable while /prompt is in flight.  Release
            # that claim even though there is no ComfyUI id to cancel yet.
            if requested_prompt_id:
                return web.json_response({"ok": False, "error": "当前分析任务尚未绑定 prompt，未取消其他任务。",
                                          "session": self.analysis_status(self.project_path(project))}, status=409)
            try:
                store.cancel(batch_index=active.get("batch_index"), prompt_id=None)
            except (ValueError, RuntimeError) as exc:
                return web.json_response({"ok": False, "error": str(exc),
                                          "session": self.analysis_status(self.project_path(project))}, status=409)
            st = self.state(self.project_path(project))
            st.pop("analysis_run", None)
            self.save_state(self.project_path(project), st)
            return web.json_response({"ok": True, "session": self.analysis_status(self.project_path(project))})
        prompt_id = requested_prompt_id or active_prompt_id
        if prompt_id != active_prompt_id:
            return web.json_response({"ok": False, "error": "当前分析任务已变化，未取消其他任务。",
                                      "session": self.analysis_status(self.project_path(project))}, status=409)
        try:
            await self.cancel_prompt(prompt_id)
            if state:
                store.cancel(batch_index=active.get("batch_index"), prompt_id=prompt_id)
                st = self.state(self.project_path(project))
                if (st.get("analysis_run") or {}).get("prompt_id") == prompt_id:
                    st.pop("analysis_run", None)
                self.save_state(self.project_path(project), st)
        except (ValueError, RuntimeError) as exc:
            return web.json_response({"ok": False, "error": str(exc),
                                      "session": self.analysis_status(self.project_path(project))}, status=409)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"取消任务失败：{exc}"}, status=502)
        return web.json_response({"ok": True, "session": self.analysis_status(self.project_path(project))})

    async def file(self, request):
        pp = os.path.realpath(self.project_path(request.query.get("project", "")))
        full = os.path.realpath(os.path.join(pp, request.query.get("path", "")))
        if not (full == pp or full.startswith(pp + os.sep)) or not os.path.isfile(full):
            raise web.HTTPNotFound()
        return web.FileResponse(full)

    def attach(self, routes: web.RouteTableDef) -> None:
        routes.get("/afe")(self.index_redirect)
        routes.get("/afe/")(self.index)
        routes.get("/afe/static/{name}")(self.static)
        routes.get("/afe/api/options")(self.options)
        routes.get("/afe/api/project")(self.get_project)
        routes.get("/afe/api/analysis/status")(self.analysis_status_api)
        routes.post("/afe/api/analysis/recover")(self.recover_analysis)
        routes.post("/afe/api/analysis/retry")(self.retry_analysis_batch)
        routes.post("/afe/api/settings")(self.save_settings)
        routes.post("/afe/api/run")(self.run)
        routes.post("/afe/api/collect")(self.collect)
        routes.post("/afe/api/cancel")(self.cancel)
        routes.get("/afe/api/file")(self.file)
        routes.post("/afe/api/upload")(self.upload_ref)
        routes.post("/afe/api/ref/delete")(self.delete_ref)

    async def index_redirect(self, request):
        raise web.HTTPFound("/afe/")



def _is_route_table(value) -> bool:
    return (value is not None and callable(getattr(value, "get", None))
            and callable(getattr(value, "post", None)))


def _route_table_has_afe_routes(routes) -> bool:
    if getattr(routes, "_afe_routes_registered", False):
        return True
    items = getattr(routes, "_items", ())
    return any(getattr(item, "path", None) == "/afe/" for item in items)


def _runtime_objects(prompt_server, comfy_server) -> list[object]:
    objects = []
    instance = getattr(prompt_server, "instance", None)
    if instance is not None:
        objects.append(instance)
    for candidate in (getattr(comfy_server, "server", None),
                      getattr(comfy_server, "prompt_server", None),
                      prompt_server, comfy_server):
        if candidate is not None and candidate not in objects:
            objects.append(candidate)
    return objects


def _resolve_comfy_runtime(prompt_server, comfy_server):
    objects = _runtime_objects(prompt_server, comfy_server)
    route_candidates = []
    for owner in objects:
        routes = getattr(owner, "routes", None)
        if _is_route_table(routes):
            route_candidates.append((owner, routes))
    if not route_candidates:
        raise RuntimeError(
            "no usable ComfyUI route table found; checked PromptServer.instance.routes, "
            "PromptServer.routes, server.routes, and server module routes"
        )

    _, routes = route_candidates[0]
    port = None
    for owner in objects:
        value = getattr(owner, "port", None)
        if value is not None:
            try:
                port = int(value)
            except (TypeError, ValueError):
                port = None
            if port:
                break
        args = getattr(owner, "args", None)
        value = getattr(args, "port", None)
        if value is not None:
            try:
                port = int(value)
            except (TypeError, ValueError):
                port = None
            if port:
                break
    if port is None:
        try:
            from comfy.cli_args import args as cli_args
            port = int(getattr(cli_args, "port"))
        except (ImportError, AttributeError, TypeError, ValueError):
            pass
    if not port:
        raise RuntimeError(
            "no usable ComfyUI port found; checked server.port, server.args.port, "
            "and comfy.cli_args.args.port"
        )
    return routes, port


def register() -> None:
    """Register AFE routes on ComfyUI's existing server without starting another one."""
    from importlib import import_module

    comfy_server = import_module("server")
    prompt_server = getattr(comfy_server, "PromptServer", None)
    if prompt_server is None:
        raise RuntimeError("ComfyUI server module has no PromptServer")
    import folder_paths

    routes, port = _resolve_comfy_runtime(prompt_server, comfy_server)

    def classes():
        import nodes
        return nodes.NODE_CLASS_MAPPINGS

    def options():
        from ai_film_editor_nodes.nodes.director.script_full_parser_node import AFE_ScriptFullParser as P
        return {"styles": P.RENDER_STYLES, "episodes": P.EPISODE_FORMATS}

    if _route_table_has_afe_routes(routes):
        logger.info("AFE web UI already registered at /afe/")
        return
    api = Api(out_dir=folder_paths.get_output_directory,
              comfy_base=lambda: f"http://127.0.0.1:{port}",
              node_classes=classes, options=options)
    api.attach(routes)
    try:
        routes._afe_routes_registered = True
    except AttributeError:
        pass
    logger.info("AFE web UI available at /afe/")

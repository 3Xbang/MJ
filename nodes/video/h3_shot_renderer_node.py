"""
AFE_H3Director — the /afe/ video step, on MiniMax H3's first/last-frame director path.

Each shot is one fl2v sample (or several, when it is longer than ~15 s):
  UNETLoader(fl2va) -> MiniMaxH3SigmaShift(video 12, audio 3)
  CLIPLoader(type=minimax) + video VAE + audio VAE
  MiniMaxH3ImageToVideo(first_frame=opening) -> KSampler -> video VAE + audio VAE
The opening frame is this shot's keyframe, or the previous shot's last frame when the
camera continues. Picture and stereo audio are written into the same mp4.
Clips land in <output>/afe_projects/<project>/clips/ so the assembler can join them.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time

import numpy as np
import torch

from ai_film_editor_nodes.nodes.director.shot_assets import assignment_matches
from ai_film_editor_nodes.nodes.video.asset_stamp import read_stamp, read_used
from ai_film_editor_nodes.nodes.video._common import (
    auto_all_input, call, check_interrupt, closed_result, extract_last_frame, ffmpeg_exe,
    gate_input, gate_is_open, get_node, get_shots, has_dialogue, load_png, make_progress,
    md5, parse_link_prompts, parse_shot_numbers, save_png, shot_id_of, sub_dir, write_mp4,
)
from ai_film_editor_nodes.nodes.video.h3_director import FPS, h3_canvas, segment_plan, steps_for
from ai_film_editor_nodes.nodes.video.shot_continuity import (
    PREVIOUS_SHOT_SUFFIX, finalize_render_prompt, link_shots,
)
from ai_film_editor_nodes.nodes.video.shot_prompt_contract import (
    build_video_prompt as render_contract_video, normalize_shot, render_shared_facts, supplied_prompts,
)
from ai_film_editor_nodes.nodes.video.wan_shot_renderer_node import CONTINUE_SUFFIX, parse_duration_overrides

logger = logging.getLogger("AFE_H3Director")

_UNET = "minimax_h3_fl2va_pruned_int8_convrot" + ".safetensors"
_CLIP = "qwen3vl_32b_minimax_h3_int8_convrot" + ".safetensors"
_VAE = "minimax_h3_video_vae_int8_convrot" + ".safetensors"
_AUDIO_VAE = "minimax_h3_audio_vae_fp32" + ".safetensors"

_CACHE: dict = {}


def _tail_path(clip_dir: str, shot_id: str) -> str:
    return os.path.join(clip_dir, f"{shot_id}_tail.png")


def _ensure_tail(clip_dir: str, shot_id: str) -> str:
    png = _tail_path(clip_dir, shot_id)
    if os.path.exists(png):
        return png
    mp4 = os.path.join(clip_dir, f"{shot_id}.mp4")
    if os.path.exists(mp4) and extract_last_frame(mp4, png):
        return png
    return ""


def _invalidate_clip(project_dir: str, shot_id: str, out_path: str, meta_path: str) -> None:
    paths = [out_path, meta_path, _tail_path(os.path.dirname(out_path), shot_id),
             os.path.join(project_dir, "clips_av", f"{shot_id}.mp4"),
             os.path.join(project_dir, "clips_av", f"{shot_id}.json")]
    for path in paths:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            logger.error("[AFE_H3Director] could not invalidate %s: %s", path, exc)


def build_video_prompt(shot: dict, render_style: str, speaking: bool) -> str:
    return render_contract_video(normalize_shot(shot), render_style, speaking)


def _seq(value):
    if isinstance(value, dict) and "result" in value:
        value = value["result"]
    if isinstance(value, (list, tuple)):
        return value
    return (value,)


def _load_h3():
    if "h3" in _CACHE:
        return _CACHE["h3"]
    logger.info("[AFE_H3Director] Loading MiniMax H3 (first run takes a few minutes)...")
    model = _seq(call(get_node("UNETLoader"), unet_name=_UNET, weight_dtype="default"))[0]
    model = _seq(call(get_node("MiniMaxH3SigmaShift"), model=model, shift_video=12.0, shift_audio=3.0))[0]
    clip = _seq(call(get_node("CLIPLoader"), clip_name=_CLIP, type="minimax", device="default"))[0]
    vae = _seq(call(get_node("VAELoader"), vae_name=_VAE))[0]
    audio_vae = _seq(call(get_node("VAELoader"), vae_name=_AUDIO_VAE))[0]
    _CACHE["h3"] = (model, clip, vae, audio_vae)
    logger.info("[AFE_H3Director] MiniMax H3 loaded")
    return _CACHE["h3"]


def _split_av(samples):
    tensor = samples["samples"] if isinstance(samples, dict) else samples
    parts = None
    if hasattr(tensor, "unbind"):
        try:
            parts = tensor.unbind()
        except TypeError:
            parts = None
    if parts is None and hasattr(tensor, "tensors"):
        parts = tensor.tensors
    if parts is None and isinstance(tensor, (tuple, list)):
        parts = tensor
    if parts is None:
        raise RuntimeError("H3 sample is not an audio-video latent")
    if len(parts) < 2:
        raise RuntimeError("H3 sample is missing the audio latent")
    return parts[0], parts[1]


def _as_frames(decoded) -> torch.Tensor:
    if isinstance(decoded, dict):
        decoded = decoded.get("images", decoded.get("samples"))
    if isinstance(decoded, (list, tuple)):
        decoded = decoded[0]
    if decoded.dim() == 5:
        decoded = decoded[0]
    if decoded.dim() != 4:
        raise RuntimeError(f"H3 video decode returned shape {tuple(decoded.shape)}")
    return decoded


def _as_audio(decoded) -> tuple[np.ndarray, int]:
    sample_rate = 32000
    if isinstance(decoded, dict) and "waveform" in decoded:
        sample_rate = int(decoded.get("sample_rate") or sample_rate)
        wave = decoded["waveform"]
    elif isinstance(decoded, (list, tuple)):
        wave = decoded[0]
        if len(decoded) > 1 and isinstance(decoded[1], int):
            sample_rate = decoded[1]
    else:
        wave = decoded
    if not isinstance(wave, torch.Tensor):
        wave = torch.as_tensor(wave)
    if wave.dim() == 3:
        wave = wave[0]
    if wave.dim() != 2:
        raise RuntimeError(f"H3 audio decode returned shape {tuple(wave.shape)}")
    # [channels, time] when the channel axis is the short one
    if wave.shape[0] <= 8 and wave.shape[1] > wave.shape[0]:
        wave = wave.transpose(0, 1)
    array = wave.detach().float().cpu().numpy()
    if array.ndim == 1:
        array = array[:, None]
    if array.shape[1] > 2:
        array = array[:, :2]
    if array.shape[0] < 1:
        raise RuntimeError("H3 audio decode was empty")
    return np.ascontiguousarray(array, dtype=np.float32), sample_rate


def _decode_av(samples, video_vae, audio_vae):
    video_latent, audio_latent = _split_av(samples)
    frames = _as_frames(video_vae.decode(video_latent))
    audio = _as_audio(audio_vae.decode(audio_latent))
    return frames, audio


def render_segment(models, first_frame, prompt, width, height, length, seed, steps, last_frame=None):
    """One fl2v sample. Returns (frames [T,H,W,3], (waveform [T,C], sample_rate))."""
    model, clip, vae, audio_vae = models
    canvas_w, canvas_h = h3_canvas(width, height)
    kwargs = dict(clip=clip, vae=vae, prompt=prompt, width=canvas_w, height=canvas_h,
                  length=int(length), first_frame=first_frame)
    if last_frame is not None:
        kwargs["last_frame"] = last_frame
    positive, latent = _seq(call(get_node("MiniMaxH3ImageToVideo"), **kwargs))[:2]
    negative = _seq(call(get_node("ConditioningZeroOut"), conditioning=positive))[0]
    sampled = _seq(call(
        get_node("KSampler"), model=model, seed=int(seed), steps=int(steps), cfg=1.0,
        sampler_name="euler", scheduler="simple", positive=positive, negative=negative,
        latent_image=latent, denoise=1.0,
    ))[0]
    return _decode_av(sampled, vae, audio_vae)


def _drop_prefix(frames: torch.Tensor, audio: tuple[np.ndarray, int], n: int = 1):
    frames = frames[n:]
    wave, sample_rate = audio
    drop = min(int(round(n / FPS * sample_rate)), max(0, len(wave) - 1))
    return frames, (wave[drop:], sample_rate)


def _concat_audio(parts: list[tuple[np.ndarray, int]]) -> tuple[np.ndarray, int]:
    sample_rate = parts[0][1]
    waves = []
    for wave, this_rate in parts:
        if this_rate != sample_rate:
            raise RuntimeError("H3 audio sample rate changed between segments")
        waves.append(wave)
    return np.concatenate(waves, axis=0), sample_rate


def _take(frames, audio, first: bool):
    if first:
        return frames, audio
    return _drop_prefix(frames, audio)


def render_shot(models, keyframe, prompt, width, height, duration_seconds, seed, steps,
                segment_prompts=None, segment_seconds=None):
    """One shot, possibly several fl2v rows chained on their last frames."""
    pieces = [str(item).strip() for item in (segment_prompts or []) if str(item).strip()]
    frames_out = []
    audio_out = []
    start = keyframe
    if len(pieces) > 1:
        for index, text in enumerate(pieces):
            if index < len(segment_seconds or []) and isinstance(segment_seconds[index], (int, float)) and segment_seconds[index] > 0:
                piece_seconds = float(segment_seconds[index])
            else:
                piece_seconds = float(duration_seconds) / max(1, len(pieces))
            for inner, length in enumerate(segment_plan(piece_seconds, "keyframe")):
                check_interrupt()
                seg_prompt = text if inner == 0 else text + CONTINUE_SUFFIX
                frames, audio = render_segment(
                    models, start, seg_prompt, width, height, length["frames"],
                    seed + index * 13 + inner, steps)
                frames, audio = _take(frames, audio, not frames_out)
                frames_out.append(frames)
                audio_out.append(audio)
                start = frames[-1:]
    else:
        rows = segment_plan(duration_seconds, "keyframe")
        for row in rows:
            check_interrupt()
            seg_prompt = prompt if row["index"] == 0 else prompt + CONTINUE_SUFFIX
            logger.info("[AFE_H3Director]   segment %d/%d (%d frames)",
                        row["index"] + 1, len(rows), row["frames"])
            frames, audio = render_segment(
                models, start, seg_prompt, width, height, row["frames"],
                seed + row["index"] * 13, steps)
            frames, audio = _take(frames, audio, row["index"] == 0)
            frames_out.append(frames)
            audio_out.append(audio)
            start = frames[-1:]
    if not frames_out or frames_out[0].shape[0] < 1:
        raise RuntimeError("H3 returned no frames")
    return torch.cat(frames_out, dim=0), _concat_audio(audio_out)


def write_mp4_av(frames: torch.Tensor, audio: tuple[np.ndarray, int], path: str, fps: float) -> None:
    """frames (N,H,W,3) float 0..1 and float32 waveform (T,C) -> H.264 + AAC mp4."""
    wave, sample_rate = audio
    if wave.ndim == 1:
        wave = wave[:, None]
    channels = int(wave.shape[1])
    n, h, w, _ = frames.shape
    h2, w2 = h - (h % 2), w - (w % 2)
    arr = (frames[:, :h2, :w2, :3].clamp(0, 1).cpu().numpy() * 255.0).astype(np.uint8)
    pcm_path = path + ".pcm"
    try:
        with open(pcm_path, "wb") as handle:
            handle.write(np.ascontiguousarray(wave, dtype=np.float32).tobytes())
        cmd = [
            ffmpeg_exe(), "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w2}x{h2}", "-r", str(fps), "-i", "pipe:0",
            "-f", "f32le", "-ar", str(sample_rate), "-ac", str(channels), "-i", pcm_path,
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "17", "-preset", "medium",
            "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", path,
        ]
        proc = subprocess_run(cmd, arr.tobytes())
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed writing {path}: {proc.stderr.decode(errors='replace')[:400]}")
    finally:
        if os.path.exists(pcm_path):
            os.remove(pcm_path)


def subprocess_run(cmd, stdin_bytes):
    import subprocess
    return subprocess.run(cmd, input=stdin_bytes, capture_output=True)


class AFE_H3Director:
    """Keyframe + shot data -> one mp4 per shot, picture and audio together."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "shot_sequence": ("SHOT_SEQUENCE",),
                "project_dir": ("STRING", {"forceInput": True,
                                           "tooltip": "project_dir from AFE_ShotKeyframeGenerator"}),
                "render_style": ("STRING", {
                    "default": "3D cartoon Pixar animation style, vibrant colors, high detail"}),
            },
            "optional": {
                "shots_to_render": (["all", "no_dialogue_only", "dialogue_only"], {"default": "all"}),
                "max_shots": ("INT", {"default": 0, "min": 0, "max": 500,
                                      "tooltip": "0 = all. Use 2-3 for a quick test."}),
                "width": ("INT", {"default": 480, "min": 320, "max": 1920, "step": 16}),
                "height": ("INT", {"default": 832, "min": 320, "max": 1920, "step": 16}),
                "fast_4step": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "开：8 步，先看动作。关：20 步，画面和声音更稳。"}),
                "overwrite": ("BOOLEAN", {"default": False}),
                "seed": ("INT", {"default": 42, "min": 0, "max": 2147483647}),
                "link_prompts": ("STRING", {"default": "", "multiline": True}),
                "long_take_overrides": ("STRING", {"default": ""}),
                "redo_shots": ("STRING", {"default": ""}),
                "asset_stamp": ("STRING", {
                    "default": "",
                    "tooltip": "当前选中的角色、场景和道具。和首帧记下的不一致时，这一镜先重画首帧。",
                }),
                "approved": gate_input("用 H3 导演台渲染分镜视频"),
                "auto_all": auto_all_input(),
            },
        }

    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("project_dir", "report")
    FUNCTION = "render"
    CATEGORY = "AI Film Editor/Video"
    OUTPUT_NODE = True

    def render(self, shot_sequence, project_dir, render_style,
               shots_to_render="all", max_shots=0, width=480, height=832,
               fast_4step=True, overwrite=False, seed=42,
               long_take_overrides="", link_prompts="", redo_shots="",
               approved=False, auto_all=False, asset_stamp=""):
        if not gate_is_open(approved, auto_all):
            return closed_result("分镜视频渲染（渲染前请确认首帧）", "dr")

        shots = link_shots(get_shots(shot_sequence))
        if not shots:
            raise ValueError("shot_sequence is empty")
        redo_map = parse_shot_numbers(redo_shots, default_value=1)
        overrides = parse_duration_overrides(long_take_overrides)
        link_map = parse_link_prompts(link_prompts)
        if overrides:
            shots = [dict(s, duration_seconds=overrides[shot_id_of(s, i)])
                     if shot_id_of(s, i) in overrides else s
                     for i, s in enumerate(shots)]

        canvas_w, canvas_h = h3_canvas(width, height)
        steps = steps_for(bool(fast_4step))
        kf_dir = sub_dir(project_dir, "keyframes")
        clip_dir = sub_dir(project_dir, "clips")

        todo = []
        for i, shot in enumerate(shots):
            speaking = has_dialogue(shot)
            if shots_to_render == "no_dialogue_only" and speaking:
                continue
            if shots_to_render == "dialogue_only" and not speaking:
                continue
            todo.append((i, shot, speaking))
        if max_shots and max_shots > 0:
            todo = todo[:max_shots]

        models = None
        joined = [s for s in shots if s.get("continues_previous")]
        chain = "，".join(f"{s['continuity_from']}→{s.get('shot_id')}" for s in joined) or "无"
        lines = ["🎬 H3 导演台",
                 f"画布 {canvas_w}×{canvas_h}，{steps} 步，fl2v，同步声",
                 f"收尾相连 {len(joined)} 处：{chain}"]
        bar = make_progress(len(todo))
        done = skipped = failed = redone = 0
        t_total = 0.0

        for n, (i, shot, speaking) in enumerate(todo):
            check_interrupt()
            sid = shot_id_of(shot, i)
            out_path = os.path.join(clip_dir, f"{sid}.mp4")
            meta_path = os.path.join(clip_dir, f"{sid}.json")
            kf_path = os.path.join(kf_dir, f"{sid}.png")

            if not os.path.exists(kf_path):
                _invalidate_clip(project_dir, sid, out_path, meta_path)
                lines.append(f"  ⚠️ {sid}: 缺少首帧 {kf_path}")
                failed += 1
                if bar:
                    bar.update(1)
                continue
            wanted = str(asset_stamp or "")
            stamp_path = os.path.join(kf_dir, f"{sid}.json")
            recorded = read_stamp(stamp_path)
            if wanted and recorded != wanted:
                lines.append(f"  ⚠️ {sid}: 首帧还不是现在选中的角色、场景和道具。请先重画这一镜的首帧，视频才会用上这些图。")
                failed += 1
                if bar:
                    bar.update(1)
                continue
            if not assignment_matches(read_used(stamp_path), shot):
                lines.append(f"  ⚠️ {sid}: 这一镜换过人物、道具或背景。请先重画这一镜的首帧，视频才会用上这些图。")
                failed += 1
                if bar:
                    bar.update(1)
                continue
            if shot.get("scene_assignment_error"):
                _invalidate_clip(project_dir, sid, out_path, meta_path)
                lines.append(f"  ❌ {sid}: {shot['scene_assignment_error']}")
                failed += 1
                if bar:
                    bar.update(1)
                continue

            duration = float(shot.get("duration_seconds") or 5.0)
            plan = segment_plan(duration, "keyframe")
            opening_mode = "keyframe"
            opening_path = kf_path
            if shot.get("continues_previous"):
                tail = _ensure_tail(clip_dir, str(shot.get("continuity_from") or ""))
                if tail:
                    opening_mode = "tail"
                    opening_path = tail
                    plan = segment_plan(duration, "tail")
                else:
                    lines.append(f"  ⚠️ {sid}: 上一镜还没有画面，这一镜改从自己的首帧开口")
            pieces = supplied_prompts(shot)
            prompt = finalize_render_prompt(
                build_video_prompt(shot, render_style, speaking), shot, opening_mode, link_map.get(sid, ""))
            segment_prompts = None
            if len(pieces) > 1:
                segment_prompts = list(pieces)
                if opening_mode == "tail":
                    segment_prompts[0] = segment_prompts[0] + PREVIOUS_SHOT_SUFFIX
            salt = redo_map.get(sid, 0)
            seed_eff = seed + i + salt * 9973
            with open(kf_path, "rb") as handle:
                kf_hash = hashlib.md5(handle.read()).hexdigest()
            with open(opening_path, "rb") as handle:
                opening_hash = hashlib.md5(handle.read()).hexdigest()
            sig = md5("h3", kf_hash, prompt, canvas_w, canvas_h, duration, steps, seed_eff,
                      opening_mode, opening_hash)
            contract_sig = md5(render_shared_facts(shot), speaking)

            existing = os.path.exists(out_path)
            if existing and not overwrite:
                old_sig = None
                if os.path.exists(meta_path):
                    try:
                        with open(meta_path, encoding="utf-8") as handle:
                            old_sig = json.load(handle).get("sig")
                    except Exception:
                        pass
                if old_sig == sig:
                    _ensure_tail(clip_dir, sid)
                    skipped += 1
                    if bar:
                        bar.update(1)
                    continue
                _invalidate_clip(project_dir, sid, out_path, meta_path)
                redone += 1
                lines.append(f"  ♻️ {sid}: 输入有变化，重新渲染")
            elif existing and overwrite:
                _invalidate_clip(project_dir, sid, out_path, meta_path)

            logger.info("[AFE_H3Director] %d/%d %s (%.0fs, %d segment(s), %s)",
                        n + 1, len(todo), sid, duration, len(plan), opening_mode)
            t0 = time.time()
            try:
                if models is None:
                    models = _load_h3()
                rendered = render_shot(
                    models, load_png(opening_path), prompt, width, height, duration,
                    seed_eff, steps,
                    segment_prompts=segment_prompts,
                    segment_seconds=shot.get("customer_segment_seconds") or [])
                if isinstance(rendered, tuple):
                    frames, audio = rendered
                    write_mp4_av(frames, audio, out_path, FPS)
                else:
                    frames = rendered
                    write_mp4(frames, out_path, FPS)
                save_png(frames[-1:], _tail_path(clip_dir, sid))
                with open(meta_path, "w", encoding="utf-8") as handle:
                    json.dump({
                        "sig": sig, "contract_sig": contract_sig, "keyframe_sig": kf_hash,
                        "prompt_sig": md5(prompt), "prompt": prompt, "render_style": render_style,
                        "shot_id": sid, "duration": duration, "seed": seed_eff,
                        "opening": opening_mode, "continued_from": shot.get("continuity_from") or "",
                        "engine": "h3", "canvas": [canvas_w, canvas_h], "steps": steps,
                        "director": plan,
                    }, handle, ensure_ascii=False)
                done += 1
                dt = time.time() - t0
                t_total += dt
                if opening_mode == "tail":
                    lines.append(f"  🔗 {sid}: 接上 {shot.get('continuity_from')} 的最后一帧，用时 {dt:.0f}s")
                elif len(plan) > 1:
                    lines.append(f"  🔗 {sid}: 长镜头 {duration:.0f}s = {len(plan)} 段接续，用时 {dt:.0f}s")
            except Exception as exc:
                _invalidate_clip(project_dir, sid, out_path, meta_path)
                logger.error("[AFE_H3Director] %s failed: %s", sid, exc)
                lines.append(f"  ❌ {sid}: {exc}")
                failed += 1
            try:
                import comfy.model_management as mm
                mm.soft_empty_cache()
            except Exception:
                pass
            if bar:
                bar.update(1)

        avg = f"，平均 {t_total / done:.0f}s/镜头" if done else ""
        pace = "8 步" if fast_4step else "20 步"
        lines.insert(1, f"新渲染 {done}（其中因变化重做 {redone}）/ 未变化跳过 {skipped} / 失败 {failed} / 本次范围 {len(todo)}{avg}（{pace}）")
        lines.append(f"目录：{clip_dir}")
        report = "\n".join(lines)
        if failed:
            raise RuntimeError(
                "H3 director blocked because one or more shots failed. "
                "Stale clips were invalidated; resolve the reported shots and retry.\n" + report
            )
        return {"ui": {"text": [report]}, "result": (project_dir, report)}

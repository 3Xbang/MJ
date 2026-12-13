"""One person per character slot for Qwen Image 2.1.

The official Qwen Image 2.1 edit path keeps identity from a single reference photo.
A turnaround or contact sheet in that slot is drawn as extra people. Portrait uploads
stay whole, so a selected original of one standing person is unchanged. A wide or
stacked sheet keeps the first full-body panel.
"""
from __future__ import annotations

import torch


def single_person_reference(image: torch.Tensor) -> torch.Tensor:
    if image is None or image.ndim < 3:
        return image
    if image.ndim == 3:
        image = image.unsqueeze(0)
    frame = image[:1]
    _, height, width, _ = frame.shape
    if height < 8 or width < 8:
        return frame
    gray = frame[0].float().mean(dim=-1)
    if width > height * 1.15:
        cut = _gutter(gray.var(dim=0), 0.28, 0.55)
        if cut is None and width > height * 1.7:
            cut = width // 3
        if cut is not None and 16 < cut < width - 8:
            frame = frame[:, :, :cut, :]
    elif height > width * 1.35:
        cut = _gutter(gray.var(dim=1), 0.28, 0.55)
        if cut is not None and 16 < cut < height - 8:
            frame = frame[:, :cut, :, :]
    return frame.contiguous()


def _gutter(variance: torch.Tensor, start: float, end: float):
    """Index of a quiet band that splits a sheet into panels, or None."""
    count = int(variance.shape[0])
    lo, hi = int(count * start), int(count * end)
    if hi - lo < 6:
        return None
    band = variance[lo:hi]
    level = torch.median(variance.float()) * 0.45
    quiet = (band <= level).tolist()
    best = 0
    best_at = None
    run = 0
    run_start = 0
    for index, flag in enumerate(quiet):
        if flag:
            if run == 0:
                run_start = index
            run += 1
            if run > best:
                best = run
                best_at = run_start + run // 2
        else:
            run = 0
    if best < 3 or best_at is None:
        return None
    return lo + best_at

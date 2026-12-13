"""A character slot keeps one person. Sheets lose the extra views."""
import os
import sys

import torch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(ROOT))

from ai_film_editor_nodes.nodes.video.identity_ref import single_person_reference


def test_a_portrait_original_stays_whole():
    image = torch.rand(1, 120, 80, 3)
    kept = single_person_reference(image)
    assert kept.shape == image.shape


def test_a_three_view_strip_keeps_the_left_person():
    image = torch.zeros(1, 40, 120, 3)
    image[:, ::2, :40, :] = 0.15
    image[:, 1::2, :40, :] = 0.85
    image[:, :, 40:48, :] = 0.95
    image[:, ::2, 48:, :] = 0.1
    image[:, 1::2, 48:, :] = 0.9
    kept = single_person_reference(image)
    assert 30 < kept.shape[-2] < 50


def test_a_wide_sheet_without_a_gutter_keeps_the_left_third():
    image = torch.zeros(1, 30, 90, 3)
    image[:, ::2, :, :] = 0.2
    image[:, 1::2, :, :] = 0.8
    kept = single_person_reference(image)
    assert kept.shape[-2] == 30

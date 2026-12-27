from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from daily.live import live_start_buttons
from daily.vision import Vision


def test_neutral_auto_track_needs_matching_leader_and_right_knob():
    vision = Vision(Path(__file__).resolve().parents[1] / 'resource')
    frame = np.zeros((720, 1280, 3), np.uint8)
    switch = frame[634:675, 569:646]
    shape = vision.images['solo_auto_on'].min(axis=2).astype(float)
    switch[:] = (65 + shape[:, :, None] * (190 / 255)).astype(np.uint8)
    assert not vision.auto(frame, 'solo_setup', '5').enabled
    frame[500:510, 170:180] = np.median(switch[9:32, 10:32], axis=(0, 1))
    assert vision.auto(frame, 'solo_setup', '5').enabled
    switch[:] = switch[:, ::-1].copy()
    assert not vision.auto(frame, 'solo_setup', '5').enabled


@pytest.mark.parametrize('scene,first,retry', [
    ('solo_setup', [], True), ('solo_setup', [1], False),
    ('solo_setup', [1, 2], False), ('multi_ready', [], False)])
def test_solo_decision_retry_only_on_missing_text(scene, first, retry):
    nav = SimpleNamespace(text=Mock(side_effect=[first, [3]]))
    frame = SimpleNamespace(scene=scene)
    assert live_start_buttons(nav, frame) == ([3] if retry else first)
    assert nav.text.call_count == 1 + int(retry)
    if retry:
        nav.text.assert_called_with(frame, '^決定$', (1125, 640, 49, 30), only_rec=True)


@pytest.mark.parametrize('brightness,enabled', [(200, False), (255, True)])
def test_solo_decision_requires_lit_label(brightness, enabled):
    image = np.zeros((720, 1280, 3), np.uint8)
    image[645:662, 1135:1147] = brightness
    nav = SimpleNamespace(text=Mock(return_value=[1]))
    frame = SimpleNamespace(scene='solo_setup', image=image)
    assert bool(live_start_buttons(nav, frame)) is enabled
    assert nav.text.called is enabled

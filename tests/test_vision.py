from pathlib import Path

import numpy as np
import pytest

import daily.vision as vision_module
from daily.vision import Match, Vision, parse_remaining

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('text,expected', [('還有 3K 次', 3000), ('1.5K', 1500),
    ('2萬', 20000), ('0', 0), ('AUTO', None), ('', None), ('10/10', None), ('-1', None)])
def test_auto_remaining_count(text, expected):
    assert parse_remaining(text) == expected


def test_unknown_frame_has_no_scene():
    vision = Vision(ROOT / 'resource')
    assert vision.scene(np.zeros((720, 1280, 3), dtype=np.uint8)) is None


@pytest.mark.parametrize('boost', [True, False])
def test_solo_setup_soft_outline_requires_boost_button(boost):
    vision = Vision(ROOT / 'resource')
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    template = vision.images['solo_setup']
    noise = (np.indices(template.shape[:2]).sum(0) % 2) * 90
    frame[100:160, 1020:1220] = np.maximum(template - noise[:, :, None], 0)
    if boost:
        frame[631:683, 904:950] = vision.images['solo_boost_button']
    assert vision.scene(frame) == ('solo_setup' if boost else None)


def test_solo_boost_alone_cannot_identify_setup():
    vision = Vision(ROOT / 'resource')
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[631:683, 904:950] = vision.images['solo_boost_button']
    assert vision.scene(frame) is None


def test_overlay_cannot_be_normalized_as_an_arbitrary_desktop():
    with pytest.raises(ValueError):
        Vision.normalize(np.zeros((1080, 1728, 3), dtype=np.uint8))


def test_normalize_returns_720p_frame_without_resizing(monkeypatch):
    def forbid_resize(*args, **kwargs):
        raise AssertionError('cv2.resize should not be called for 1280x720 frames')

    monkeypatch.setattr(vision_module.cv2, 'resize', forbid_resize)
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    assert Vision.normalize(frame) is frame


def test_normalize_resizes_1080p_frame_to_720p():
    source = np.zeros((1080, 1920, 3), dtype=np.uint8)
    source[:, :960] = 200
    normalized = Vision.normalize(source)
    assert normalized.shape == (720, 1280, 3)
    assert normalized is not source
    assert int(normalized[360, 320, 0]) == 200
    assert int(normalized[360, 960, 0]) == 0


@pytest.mark.parametrize('invalid_frame', [
    None,
    np.zeros((0, 0, 3), dtype=np.uint8),
    np.zeros((0, 1280, 3), dtype=np.uint8),
    np.zeros((720, 0, 3), dtype=np.uint8),
])
def test_normalize_rejects_empty_frames(invalid_frame):
    with pytest.raises(ValueError, match='Empty game frame'):
        Vision.normalize(invalid_frame)


@pytest.mark.parametrize('shape', [(768, 1024, 3), (1080, 1728, 3), (1080, 2560, 3)])
def test_normalize_rejects_non_16_by_9_frames(shape):
    with pytest.raises(ValueError, match='16:9'):
        Vision.normalize(np.zeros(shape, dtype=np.uint8))


def test_notification_overlay_takes_precedence_over_unchanged_home_toolbar():
    vision = object.__new__(Vision)
    vision.anchors = {'home': {}, 'notifications': {'priority': 1}}
    vision.match = lambda frame, name: Match(name, .99, (0, 0, 10, 10))
    assert vision.scene(None) == 'notifications'

@pytest.mark.parametrize('enabled', [True, False])
def test_practice_layout_auto_requires_right_knob(enabled):
    vision = Vision(ROOT / 'resource')
    image = np.zeros((720, 1280, 3), np.uint8)
    switch = vision.images['solo_auto_on']
    image[634:675, 569:646] = switch if enabled else switch[:, ::-1]
    state = vision.auto(image, 'solo_setup', '還有 5.3K 次')
    assert state.enabled is enabled
    assert state.remaining == 5300

from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from daily.navigation import Navigator, NavigationError
from daily.vision import selected_difficulty


def song(slot):
    image = np.zeros((720, 1280, 3), np.uint8)
    x = (675, 763, 850, 938)[slot]
    cv2.rectangle(image, (x-37, 600), (x+37, 650), (255,)*3, -1)
    cv2.rectangle(image, (x-14, 610), (x+14, 640), (0,)*3, -1)
    assert selected_difficulty(image, solo=True) == slot
    return SimpleNamespace(scene='song_select', image=image)


@pytest.mark.parametrize('slot', range(4))
def test_solo_verify_expert_before_decision(slot):
    nav = Navigator.__new__(Navigator)
    calls = []
    nav.observe = lambda: song(3 if calls else slot)
    nav.text = lambda frame, pattern, roi: [SimpleNamespace(box=(903, 653, 70, 16) if 'EXPERT' in pattern else (1140, 625, 50, 20))]
    nav.inputs = SimpleNamespace(click=lambda *xy: calls.append(xy), pause=lambda _: None)
    nav.wait_for = lambda scenes: scenes
    assert nav.to_solo_setup() == {'solo_setup'}
    assert calls == ([] if slot == 3 else [(938, 625)]) + [(1165, 635)]
    calls.clear()
    nav.observe = lambda: song(1)
    with pytest.raises(NavigationError):
        nav.to_solo_setup()
    assert calls == [(938, 625)]

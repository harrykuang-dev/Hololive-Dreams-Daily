from pathlib import Path
import cv2
import numpy as np
import pytest

from daily.vision import Vision
from daily.rewards import claim_button_state


@pytest.mark.parametrize("hue", [0, 28, 55, 103, 122, 156])
def test_accent_does_not_identify_button_state(hue):
    frame = np.zeros((720, 1280, 3), np.uint8)
    box = 1050, 620, 120, 38
    for value, expected in ((255,"claimable"), (209,"empty"), (238,"unknown")):
        frame[606:670, 1020:1200] = cv2.cvtColor(np.uint8([[[hue, 100, value]]]), cv2.COLOR_HSV2BGR)[0,0]
        assert claim_button_state(frame, box) == expected
    frame.fill(255)
    assert claim_button_state(frame, box) == "unknown"


@pytest.mark.parametrize("hue", [1, 36, 70, 101, 123, 153])
def test_gamepad_needs_shape_under_different_accents(hue):
    vision = Vision(Path(__file__).resolve().parents[1]/"resource")
    frame = np.zeros((720, 1280, 3), np.uint8)
    hsv = cv2.cvtColor(vision.images["home_games_dxgi"], cv2.COLOR_BGR2HSV)
    hsv[:,:,0] = hue
    frame[37:61,814:843] = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    assert vision.match(frame, "home_games_button")
    frame[37:61,814:843] = frame[43,829]
    assert not vision.match(frame, "home_games_button")


def test_notification_over_toolbar_takes_priority(tmp_path):
    from daily.navigation import Navigator
    nav = Navigator.__new__(Navigator)
    nav.vision = Vision(Path(__file__).resolve().parents[1]/'resource')
    nav.vision.scene = lambda image: 'home'
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[36:77,39:257] = nav.vision.images['notification_header_en']
    assert nav.interpret(frame).scene == 'notifications'

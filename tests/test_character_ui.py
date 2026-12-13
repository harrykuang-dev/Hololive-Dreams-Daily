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


@pytest.mark.parametrize('scene, name', [('solo_setup', 'solo_auto_on'), ('multi_ready', 'multi_auto_on')])
@pytest.mark.parametrize('hue', [0, 45, 103, 140])
def test_auto_requires_right_knob_and_active_track(scene, name, hue):
    vision = Vision(Path(__file__).resolve().parents[1] / 'resource')
    frame = np.zeros((720, 1280, 3), np.uint8)
    x, y, w, h = vision.anchors[name]['roi']
    hsv = cv2.cvtColor(vision.images[name], cv2.COLOR_BGR2HSV)
    hsv[:, :, 0] = hue
    switch = frame[y:y+h, x:x+w]
    switch[:] = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    assert vision.auto(frame, scene, '2').enabled
    switch[:] = cv2.flip(switch, 1)
    assert not vision.auto(frame, scene, '2').enabled
    hsv[:, :, 1] = 0
    switch[:] = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    assert not vision.auto(frame, scene, '2').enabled


def test_portal_page_requires_arrow_three_buttons_and_unique_indicator():
    from daily.navigation import Navigator, Observation
    nav = Navigator.__new__(Navigator)
    nav.vision = Vision(Path(__file__).resolve().parents[1] / 'resource')
    frame = np.zeros((720, 1280, 3), np.uint8)
    page = Observation(frame, 'minigame_portal', 0)
    for x in [175, 558, 942]:
        frame[581:638, x:x+164] = nav.vision.images['portal_go']
    cv2.circle(frame, (720, 688), 5, (255,)*3, -1)
    assert nav.portal_page(page) is None
    cv2.fillConvexPoly(frame, np.array([[1226, 344], [1245, 360], [1226, 376]]), (255,)*3)
    assert nav.portal_page(page) == 250
    cv2.circle(frame, (610, 688), 5, (255,)*3, -1)
    assert nav.portal_page(page) is None


def test_navigation_capture_resumes_even_if_module_fails():
    from types import SimpleNamespace
    from daily.capture import worker_capture
    released = []
    frames = SimpleNamespace(close=lambda: released.append(True))
    nav = SimpleNamespace(frames=frames)
    with pytest.raises(RuntimeError):
        with worker_capture(nav):
            assert nav.frames is None
            raise RuntimeError()
    assert nav.frames is frames
    assert released == [True]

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


@pytest.mark.parametrize('hue', [0, 28, 55, 90, 121, 156])
def test_tinted_headers_and_settings_still_require_their_shapes(hue):
    vision = Vision(Path(__file__).resolve().parents[1]/'resource')
    for name in ('home', 'live_portal', 'multi_portal', 'live_result', 'solo_setup', 'multi_ready',
                 'jump_result', 'cooking_result', 'fishing_setup_second', 'fishing_map_second', 'high_low_close',
                 'energy_minus', 'energy_plus', 'minigame_portal', 'event_missions'):
        frame = np.zeros((720, 1280, 3), np.uint8)
        x, y, w, h = vision.anchors[name]['roi']
        hsv = cv2.cvtColor(vision.images[name], cv2.COLOR_BGR2HSV)
        hsv[:, :, 0] = hue
        hsv[:, :, 1] = hsv[:, :, 1] * .6
        patch = frame[y:y+h, x:x+w]
        patch[:] = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        assert vision.match(frame, name), name
        patch[:] = patch[h//2, w//2].copy()
        assert not vision.match(frame, name), name


@pytest.mark.parametrize('drop', [0, 7, 14])
@pytest.mark.parametrize('hue', [0, 60, 102, 156])
def test_animated_next_arrow_with_recolored_key_and_unreadable_dialogue(drop, hue):
    from daily.navigation import Navigator, Observation
    nav = Navigator.__new__(Navigator)
    nav.vision = Vision(Path(__file__).resolve().parents[1]/'resource')
    nav.text = lambda *a: []
    page = np.zeros((720, 1280, 3), np.uint8)
    observation = Observation(page, None, 0)
    hsv = cv2.cvtColor(nav.vision.images['park_dialogue_next'][:, :31], cv2.COLOR_BGR2HSV)
    hsv[:, :, 0] = hue
    page[674:706, 980:1011] = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    assert not nav.park_dialogue_footer(observation)
    tip = np.array([[1025, 683], [1049, 683], [1037, 696]]) + (0, drop)
    cv2.fillConvexPoly(page, tip.astype(np.int32), (255,)*3)
    assert nav.park_dialogue_footer(observation)
    page[674:706, 980:1011] = 0
    assert not nav.park_dialogue_footer(observation)


@pytest.mark.parametrize('accent', [(45, 35, 208), (255, 120, 104), (65, 205, 220),
                                    (190, 183, 177), (36, 45, 50), (200, 180, 236)])
def test_toolbar_excludes_the_animated_park_backdrop_and_needs_two_icons(accent):
    vision = Vision(Path(__file__).resolve().parents[1]/'resource')
    frame = np.random.default_rng(401).integers(0, 200, (720, 1280, 3), dtype=np.uint8)
    pattern = vision.images['home']
    strip = frame[24:109, 800:985]
    white = pattern.min(2) > 218
    ink = (pattern.min(2) < 90) & (pattern.max(2) < 170)
    strip[white] = 252
    strip[ink] = accent
    assert set(vision.toolbar_icons(frame)) == {'遊戲', 'Live', '任務'}
    assert vision.scene(frame) == 'home'
    strip[:, 155:] = 65
    assert vision.scene(frame) == 'home'
    faded = (frame * .65).astype(np.uint8)
    assert not vision.toolbar_icons(faded)
    assert vision.scene(faded) != 'home'
    strip[:, 65:] = 65
    assert vision.scene(frame) != 'home'


@pytest.mark.parametrize('name, y', [('daily', 260), ('weekly', 340), ('season', 430)])
def test_mission_selection_uses_both_edges_when_cursor_covers_only_selected_word(name, y):
    from types import SimpleNamespace
    from daily.rewards import mission_tab
    tabs = [SimpleNamespace(text=text, box=(169, cy-11, 46, 22))
            for text, cy in [('每日', 260), ('每週', 340), ('赛季', 430)] if cy != y]
    image = np.full((720, 1280, 3), 50, np.uint8)
    image[y-12:y+12, 105:273] = 250
    assert mission_tab(image, tabs) == name
    assert mission_tab(image, tabs[:1]) is None
    assert mission_tab(image, tabs+tabs[:1]) is None
    other_y = tabs[0].box[1]+11
    image[other_y-12:other_y+12, 105:273] = 250
    assert mission_tab(image, tabs) is None
    image[y-12:y+12, 105:273] = 40
    assert mission_tab(image, tabs) is None
    image[y-12:y+12, 105:273] = 250
    image[other_y-12:other_y+12, 105:273] = 50
    image[y-12:y+12, 247:273] = 85
    assert mission_tab(image, tabs) is None


def test_raft_entry_waits_through_one_unreadable_park_frame():
    from types import SimpleNamespace
    from daily.navigation import Navigator
    frames = iter([SimpleNamespace(scene=None), SimpleNamespace(scene='home')])
    portal = SimpleNamespace(scene='minigame_portal')
    calls = []
    nav = SimpleNamespace(observe=lambda: next(frames), inputs=SimpleNamespace(pause=lambda _: None),
                          to_minigame_portal=lambda: portal,
                          choose_minigame=lambda page, *a, **kw: calls.append(page))
    Navigator.open_raft_portal(nav)
    assert calls == [portal]


@pytest.mark.parametrize('label, destination', [('Live', 'live_portal'), ('任務', 'daily_missions')])
@pytest.mark.parametrize('count', [0, 1, 2])
def test_park_click_uses_only_confirmed_toolbar_icons_when_labels_are_missing(label, destination, count):
    from types import SimpleNamespace
    from daily.inputs import Cancelled
    from daily.navigation import Navigator, Observation
    nav = Navigator.__new__(Navigator)
    nav.text = lambda *a: []
    nav.wait_for = lambda scenes: Observation(None, next(iter(scenes)), 0)
    icons = [(label, (900, 35, 34, 42)), ('遊戲', (814, 37, 29, 24))]
    nav.vision = SimpleNamespace(toolbar_icons=lambda _: dict(icons[:count]))
    clicks = []
    def stop(_):
        raise Cancelled()
    nav.inputs = SimpleNamespace(click=lambda *xy: clicks.append(xy), pause=stop)
    if count < 2:
        with pytest.raises(Cancelled):
            nav.click_text('home', '^'+label+'$', destination)
        assert not clicks
    else:
        assert nav.click_text('home', '^'+label+'$', destination).scene == destination
        assert clicks == [(917, 56)]


@pytest.mark.parametrize('left, right', [((12, 11, 49), (225, 140, 160)),
                                          ((149, 93, 17), (80, 128, 249))])
def test_notification_heading_survives_a_translucent_background_above_toolbar(left, right, tmp_path):
    from daily.navigation import Navigator
    nav = Navigator.__new__(Navigator)
    vision = nav.vision = Vision(Path(__file__).resolve().parents[1]/'resource')
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[24:109, 800:985] = vision.images['home']
    assert vision.scene(frame) == 'home'
    icon = vision.images['notifications']
    band = frame[32:82, 26:136]
    band[:] = np.linspace(left, right, band.shape[1])
    assert vision.scene(frame) == 'home'
    foreground = icon.min(2) >= 159
    band[foreground] = icon[foreground]
    assert nav.interpret(frame).scene == 'notifications'
    band[:, 47:] = 65
    assert not vision.match(frame, 'notifications')


@pytest.mark.parametrize('hue', [0, 35, 65, 97, 124, 156])
def test_include_auto_requires_a_checkmark_not_just_a_white_highlight(hue):
    from daily.multiplayer import include_auto_checked
    frame = np.zeros((720, 1280, 3), np.uint8)
    box = frame[109:136, 939:965]
    fill = cv2.cvtColor(np.uint8([[[hue, 96, 255]]]), cv2.COLOR_HSV2BGR)[0, 0]
    box[:] = fill
    assert not include_auto_checked(frame)
    cv2.circle(box, (13, 13), 6, (255,)*3, -1)
    assert not include_auto_checked(frame)
    box[:] = fill
    cv2.polylines(box, [np.array([[6, 13], [11, 18], [20, 9]], np.int32)], False, (255,)*3, 4)
    assert include_auto_checked(frame)
    box[:] = cv2.flip(box, 1)
    assert not include_auto_checked(frame)
    box[:] = cv2.cvtColor(cv2.cvtColor(box, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    assert not include_auto_checked(frame)


@pytest.mark.parametrize('accent', [(157, 144, 254), (144, 224, 160), (187, 112, 76)])
def test_teleport_checks_both_striped_borders_emblem_and_caption(accent):
    from daily.navigation import Navigator
    frame = np.full((720, 1280, 3), accent, np.uint8)
    for start in (31, 648):
        for x in range(0, 1280, 43):
            cv2.line(frame, (x, start+38), (x+24, start), (250,)*3, 14)
    assert not Navigator.park_teleport_loading(frame)
    frame[218:357, 582:698] = 255
    assert not Navigator.park_teleport_loading(frame)
    frame[490:525, 589:691] = 255
    assert Navigator.park_teleport_loading(frame)
    frame[630:] = accent
    assert not Navigator.park_teleport_loading(frame)


def test_empty_team_blocks_live_even_if_auto_is_on():
    from daily.live import empty_live_team
    image = np.zeros((720, 1280, 3), np.uint8)
    for x in (491, 651, 811, 971, 1131):
        assert not empty_live_team(image)
        image[273:302, x-4:x+4] = 240
        image[283:291, x-15:x+14] = 240
    assert empty_live_team(image)
    image[261:315, 465:518] = 250
    assert not empty_live_team(image)

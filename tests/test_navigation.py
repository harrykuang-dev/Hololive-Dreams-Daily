from types import SimpleNamespace
from pathlib import Path

import numpy as np
import pytest

from daily import navigation
from daily.inputs import Cancelled
from daily.navigation import EntryUnavailable, NavigationError, Navigator, Observation


class Capture:
    succeeded = True
    def wait(self): return self
    def get(self): return np.zeros((720, 1280, 3), dtype=np.uint8)


class Context:
    def __init__(self, words):
        self.tasker = SimpleNamespace(stopping=False,
                                      controller=SimpleNamespace(post_screencap=lambda: Capture()))
        self.words = words
        self.recognition_calls = []

    def run_recognition(self, name, image, override):
        self.recognition_calls.append((name, override))
        return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text=w, box=(1, 2, 3, 4)) for w in self.words])


@pytest.mark.parametrize('mode', ['home', 'still_unknown', 'live_result', 'black', 'text'])
def test_unknown_overlay_recovery_has_a_single_blank_probe(tmp_path, monkeypatch, mode):
    navigator = Navigator(Context([]), Path(__file__).resolve().parents[1] / 'resource', tmp_path)
    screen = np.zeros((720, 1280, 3), dtype=np.uint8)
    if mode != 'black':
        screen[:400] = 150
    unknown = Observation(screen, None, 0)
    home = Observation(screen, 'home', 0)
    events = []
    clock = [0]
    monkeypatch.setattr(navigation.time, 'monotonic', lambda: clock[0])
    navigator.save = lambda *args: None
    def pause(duration):
        clock[0] += duration
        if clock[0] > 20:
            raise Cancelled('test stopped during recognition')

    navigator.inputs = SimpleNamespace(click=lambda *xy: events.append(xy), pause=pause)
    navigator.observe = lambda: home if mode == 'home' and events else unknown
    navigator.text = lambda observation, pattern, roi: (
        [SimpleNamespace(text='繼續')] if mode == 'text' and pattern == '.+' else [])
    navigator.vision.match = lambda *args: None
    navigator.high_low_idle_table = lambda _: None
    navigator.gift_transfer_dialogue = lambda _: False
    navigator.wait_for = lambda *args, **kwargs: home
    if mode == 'live_result':
        navigator._last_known_scene = 'live_result'
    if mode == 'home':
        assert navigator.to_home() is home
    else:
        for _ in range(2):
            clock[0] = 0
            with pytest.raises(Cancelled):
                navigator.to_home()
    assert events == ([(640, 697)] if mode in {'home', 'still_unknown'} else [])


@pytest.mark.parametrize(('labels', 'matches'), [
    (['已於其他裝置登入，即將返回標題畫面'], True),
    (['已於其他装置登入，即将返回標题畫面'], True),
    (['已于其他装置登入，即将返回标题画面'], True),
    (['已於其他裝置登入，', '即將返回標題畫面'], True),
    (['即將返回標題畫面'], False),
    (['已於其他裝置登入'], False),
    (['每日已更新，即將返回標題畫面'], False),
])
def test_session_displaced_requires_the_full_notice(labels, matches):
    navigator = Navigator.__new__(Navigator)
    navigator.text = lambda *args: [
        SimpleNamespace(text=text, box=(index, 0, 1, 1)) for index, text in enumerate(labels)]
    assert navigator.session_displaced_notice(None) is matches


@pytest.mark.parametrize('buttons', [[], ['OK', 'OK'], ['取消']])
def test_other_device_login_requires_one_ok(buttons):
    nav = Navigator.__new__(Navigator)
    nav.session_displaced_notice = lambda frame: True
    nav.text = lambda *args: [SimpleNamespace(text=value, box=(1101, 647, 35, 21)) for value in buttons]
    assert nav.displaced_button(None) is None


def test_startup_recovers_other_device_notice_and_rechecks_title(monkeypatch):
    nav = Navigator.__new__(Navigator)
    states = iter(['session_displaced', 'session_displaced', 'game_title_loading',
                   'game_title_ready', 'game_title_ready', 'game_title_ready', 'home', 'home'])
    clock = [0.]
    clicks = []
    nav.recording = None
    nav._screencap = lambda: (None, clock[0])
    nav.interpret = lambda *args, **kwargs: Observation(None, next(states), clock[0])
    nav.save = lambda *args: 'notice.png'
    nav.inputs = SimpleNamespace(click=lambda *args: clicks.append(args), pause=lambda _: None)
    labels = {390: '已於其他裝置登入，即將返回標題畫面', 980: 'OK',
              10: 'ver.1.2.3', 1000: 'CRIWARE', 520: 'TAP TO START'}
    nav.text = lambda obs, expected, roi: [SimpleNamespace(text=labels[roi[0]], box=(1101, 647, 35, 21))]
    monkeypatch.setattr(navigation.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(navigation.time, 'sleep', lambda _: clock.__setitem__(0, clock[0]+2.1))
    assert nav.wait_for({'home'}, startup=True, timeout=30).scene == 'home'
    assert clicks == [(1118, 657), (128, 576), (128, 576)]


def test_repeated_displacement_stops_without_repeated_ok(monkeypatch):
    nav = Navigator.__new__(Navigator)
    clock, clicks = [0.], []
    def observe():
        raise navigation.SessionDisplaced('notice.png', Observation(None, 'session_displaced', 0))
    nav.observe = observe
    nav.displaced_button = lambda frame: (1101, 647, 35, 21)
    nav.inputs = SimpleNamespace(click=lambda *args: clicks.append(args),
                                 pause=lambda _: clock.__setitem__(0, clock[0]+1))
    monkeypatch.setattr(navigation.time, 'monotonic', lambda: clock[0])
    with pytest.raises(navigation.SessionDisplaced):
        nav.wait_for({'home'}, startup=True, timeout=150)
    assert clicks == [(1118, 657)]


def test_startup_retries_after_long_download_without_rearming_deadline(monkeypatch):
    nav = Navigator.__new__(Navigator)
    frames = iter([(i, 'game_title_ready') for i in range(18)] + [
        (18, 'game_update'), (19, 'game_title_loading'), (190, None), (400, None),
        (700, 'game_title_ready'), (701, 'game_title_ready'), (702, 'game_title_ready'),
        (703, 'home'), (704, 'home')])
    now = [0]
    clicks = []

    def observe():
        now[0], scene = next(frames)
        return Observation(None, scene, now[0])

    nav.observe = observe
    nav.game_update_button = lambda obs: (1100, 647, 36, 22)
    nav.game_title_ready_button = lambda obs: (127, 575, 2, 2)
    nav.inputs = SimpleNamespace(click=lambda *xy: clicks.append((now[0], xy)))
    monkeypatch.setattr(navigation.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(navigation.time, 'sleep', lambda _: None)
    assert nav.wait_for({'home'}, startup=True, timeout=150).scene == 'home'
    assert clicks == [(i, (128, 576)) for i in range(0, 18, 2)] + [
        (18, (1118, 658)), (700, (128, 576)), (702, (128, 576))]


@pytest.mark.parametrize('update,limit', [(False, 150), (True, 900)])
def test_repeated_title_taps_cannot_extend_login_deadline(monkeypatch, update, limit):
    nav = Navigator.__new__(Navigator)
    now = [0]
    clicks = []
    times = iter([0, 2, 4, limit - 2, limit])

    def observe():
        now[0] = next(times)
        scene = 'game_update' if update and now[0] == 0 else 'game_title_ready'
        return Observation(None, scene, now[0])

    nav.observe = observe
    nav.game_update_button = lambda obs: (1100, 647, 36, 22)
    nav.game_title_ready_button = lambda obs: (127, 575, 2, 2)
    nav.inputs = SimpleNamespace(click=lambda *xy: clicks.append(now[0]))
    nav.save = lambda *args: 'timeout.png'
    monkeypatch.setattr(navigation.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(navigation.time, 'sleep', lambda _: None)
    with pytest.raises(NavigationError, match='逾時'):
        nav.wait_for({'home'}, startup=True, timeout=150)
    assert clicks == [0, 2, 4, limit - 2]


def test_displaced_session_preserves_screen_and_raises_before_navigation():
    navigator = Navigator.__new__(Navigator)
    navigator.inputs = SimpleNamespace(check=lambda: None)
    navigator.controller = Context([]).tasker.controller
    navigator.recording = None
    navigator.interpret = lambda *args, **kwargs: Observation(None, 'session_displaced', 0)
    navigator.save = lambda observation, name: name+'.png'
    with pytest.raises(navigation.SessionDisplaced) as failure:
        navigator.to_home()
    assert failure.value.evidence == 'session-displaced.png'


@pytest.mark.parametrize('missing', [None, '^搜尋$', '^譜面資訊$', '^決定$'])
def test_song_selection_fallback_requires_all_three_fixed_controls(missing):
    navigator = Navigator.__new__(Navigator)
    navigator.text = lambda observation, expected, roi: (
        [] if expected == missing else [SimpleNamespace(text=expected[1:-1])])
    assert navigator.song_select_controls(None) == (missing is None)


@pytest.mark.parametrize('labels,icon,accepted', [(0, True, True), (0, False, False),
                                                (1, False, True), (2, True, False)])
def test_games_navigation_requires_home_and_positive_label_or_gamepad(labels, icon, accepted):
    nav = Navigator.__new__(Navigator)
    calls = []
    nav.observe = lambda: Observation(None, 'home', 0)
    nav.to_home = lambda: calls.append('home')
    nav.wait_for = lambda scenes, **kwargs: Observation(None, next(iter(scenes)), 0)
    nav.text = lambda *a, **k: [SimpleNamespace(box=(814,37,29,24))] * labels
    nav.vision = SimpleNamespace(match=lambda *a: SimpleNamespace(box=(814,37,29,24)) if icon else None,
                                 toolbar_icons=lambda _: {})
    def cancel_wait(_):
        raise Cancelled('test stopped during recognition')
    nav.inputs = SimpleNamespace(click=lambda *a: calls.append(a), pause=cancel_wait)
    if accepted:
        assert nav.to_minigame_portal().scene == 'minigame_portal'
        assert calls == ['home', (828,49)]
    else:
        with pytest.raises(Cancelled): nav.to_minigame_portal()
        assert calls == ['home']


def test_changing_park_backdrop_requires_multiple_toolbar_labels(tmp_path):
    root = Path(__file__).resolve().parents[1]
    context = Context(['遊戲', 'Live', '任務', '成就'])
    navigator = Navigator(context, root / 'resource', tmp_path)
    assert navigator.observe().scene == 'home'
    assert context.recognition_calls[0][1]['DailyOCR']['roi'] == [700, 15, 480, 100]


@pytest.mark.parametrize('labels,icon,dialogue,scene', [
    (['任務', '成就'], True, False, 'home'),
    (['任務', '成就'], False, False, None),
    (['遊戲', '任務'], True, False, None),
    (['任務', '成就'], True, True, 'park_dialogue'),
    (['遊戲', '任務', '成就'], True, True, 'park_dialogue'),
])
def test_home_gamepad_substitutes_only_for_its_own_missing_label(tmp_path, labels, icon, dialogue, scene):
    root = Path(__file__).resolve().parents[1]
    navigator = Navigator(Context(labels), root / 'resource', tmp_path)
    navigator.vision.scene = lambda _: None
    navigator.vision.match = lambda _, name: (icon if name == 'home_games_button'
                                              else dialogue if name == 'park_dialogue_next' else None)
    assert navigator.observe().scene == scene


@pytest.mark.parametrize('missing', [None, 'Live', '活動排名', '兌換所', '活動加成'])
def test_event_home_uses_independent_labels_with_dynamic_badge(missing):
    nav = Navigator.__new__(Navigator)
    labels = {'Live', '活動排名', '兌換所', '活動加成', '遊玩方式'} - {missing}
    def text(obs, expected, roi):
        wanted = {'遊玩方式', '活動加成'} if roi[0] == 20 else (
            {'兌換所'} if roi[0] == 1160 else {'Live'} if roi[0] == 910 else {'活動排名'})
        return [SimpleNamespace(text=label) for label in labels.intersection(wanted)]
    nav.text = text
    assert nav.event_home_controls(None) == (missing is None)


def test_to_home_enters_generic_login_reward_recovery():
    nav = Navigator.__new__(Navigator)
    nav.observe = lambda: Observation(None, 'login_reward', 0)
    expected = Observation(None, 'home', 0)
    nav.wait_for = lambda scenes, **kwargs: expected if scenes == {'home'} else None
    assert nav.to_home() is expected


def test_one_generic_label_does_not_classify_unknown_scene(tmp_path):
    root = Path(__file__).resolve().parents[1]
    context = Context(['任務'])
    navigator = Navigator(context, root / 'resource', tmp_path)
    assert navigator.observe().scene is None


@pytest.mark.parametrize('heading,auto,difficulty,accepted', [
    (['難易度選擇中'], ['AUTO'], ['EASY NORMAL HARD'], True),
    (['∴難易度選擇中'], ['AUTO'], ['EASY NORMAL HARD EXPERT'], True),
    ([], ['AUTO'], ['EASY NORMAL HARD'], False),
    (['難易度選擇中']*2, ['AUTO'], ['EASY NORMAL HARD'], False),
    (['難易度選擇中'], [], ['EASY NORMAL HARD'], False),
    (['難易度選擇中'], ['AUTO'], ['EASY NORMAL'], False),
    (['難易度選擇中'], ['AUTO'], ['EASY EASY NORMAL HARD'], False)])
def test_multiplayer_ready_requires_fixed_heading_auto_and_distinct_difficulties(heading, auto, difficulty, accepted):
    nav = Navigator.__new__(Navigator)
    def text(obs, expected, roi):
        words = heading if roi[0] == 540 else auto if roi[0] == 125 else difficulty
        return [SimpleNamespace(text=word) for word in words]
    nav.text = text
    assert nav.multiplayer_ready_controls(None) == accepted


def test_multiplayer_ready_controls_override_shared_song_artwork(tmp_path):
    root = Path(__file__).resolve().parents[1]
    nav = Navigator(Context(['難易度選擇中', 'AUTO', 'EASY NORMAL HARD']), root/'resource', tmp_path)
    nav.vision.scene = lambda frame: 'song_select'
    assert nav.observe().scene == 'multi_ready'


@pytest.mark.parametrize('missing', [None, 'title', 'reason', 'cancel', 'continue'])
def test_fishing_failure_requires_unique_result_reason_and_both_controls(missing):
    nav = Navigator.__new__(Navigator)
    values = {870: ('title', '失敗'), 790: ('reason', '魚餌被吃掉了……'),
              720: ('cancel', '×取消'), 1000: ('continue', '繼續')}
    def text(obs, expected, roi):
        key, word = values[roi[0]]
        return [] if key == missing else [SimpleNamespace(text=word)]
    nav.text = text
    assert nav.fishing_failure_controls(None) == (missing is None)


def test_fishing_failure_recovery_only_cancels_without_counting_or_continuing():
    nav = Navigator.__new__(Navigator)
    nav.observe = lambda: Observation(None, 'fishing_failure', 0)
    nav.vision = SimpleNamespace(match=lambda *args: None)
    calls = []
    def click_text(source, text, destination, **kwargs):
        calls.append((source, text, destination, kwargs))
        return Observation(None, destination, 0)
    nav.click_text = click_text
    assert nav.to_home().scene == 'home'
    assert calls == [('fishing_failure', r'^[×xX✕]?\s*取消$', 'home', {'roi': (720, 620, 230, 80)})]


@pytest.mark.parametrize('title,buttons,accepted', [
    (['超過期限，已轉換'], ['OK!'], True), (['超過期限已轉換'], ['✓ OK！'], True),
    ([], ['OK!'], False), (['其他確認'], ['OK!'], False),
    (['超過期限，已轉換'], ['OK!', 'OK!'], False),
    (['超過期限，已轉換']*2, ['OK!'], False), (['超過期限，已轉換'], [], False)])
def test_expired_conversion_requires_its_exact_heading_and_unique_acknowledgement(title, buttons, accepted):
    nav = Navigator.__new__(Navigator)
    def text(obs, expected, roi):
        words = title if roi[0] == 520 else buttons
        return [SimpleNamespace(text=word, box=(850, 530, 70, 25)) for word in words]
    nav.text = text
    assert (nav.expired_conversion_button(None) is not None) == accepted


@pytest.mark.parametrize('labels,button_count,accepted', [
    (['日期已變更'], 1, True), (['日期已變更'], 2, False),
    (['其他確認'], 1, False), (['日期已變更'], 0, False)])
def test_date_recovery_requires_exact_notice_and_unique_ok(labels, button_count, accepted):
    navigator = Navigator.__new__(Navigator)
    def text(observation, expected, roi):
        words = labels if expected == '^日期已變更$' else ['OK'] * button_count
        return [SimpleNamespace(text=word, box=(1100, 649, 33, 16)) for word in words]
    navigator.text = text
    assert (navigator.date_change_button(None) is not None) == accepted


@pytest.mark.parametrize('title,buttons,accepted', [
    ('有新的檔案更新', ['前往標題畫面'], True),
    ('有新的档案更新', ['前往标题画面'], True),
    ('有新的檔案更新', ['OK'], False),
    ('已於其他裝置登入', ['前往標題畫面'], False),
    ('有新的檔案更新', ['前往標題畫面'] * 2, False)])
def test_file_update_requires_notice_and_one_return_button(title, buttons, accepted):
    nav = Navigator.__new__(Navigator)
    nav.text = lambda obs, pattern, roi: [SimpleNamespace(text=value, box=(1054, 647, 130, 23))
                                          for value in ([title] if roi[0] == 450 else buttons)]
    assert bool(nav.file_update_button(None)) == accepted


@pytest.mark.parametrize('scene', ['file_update', 'date_changed', 'login_bonus_standard', 'login_reward', 'expired_conversion', 'holowork_get', 'game_title', 'game_title_ready', 'game_update'])
def test_unchanged_recovery_notice_is_acknowledged_once_then_times_out(monkeypatch, scene):
    navigator = Navigator.__new__(Navigator)
    now, clicks = [0.], []
    def tick():
        now[0] += 1
        return now[0]
    monkeypatch.setattr(navigation.time, 'monotonic', tick)
    monkeypatch.setattr(navigation.time, 'sleep', lambda seconds: None)
    navigator.observe = lambda: Observation(None, scene, 0)
    navigator.date_change_button = lambda observation: (1100, 649, 33, 16)
    navigator.file_update_button = navigator.date_change_button
    navigator.received_reward_button = navigator.date_change_button
    navigator.standard_login_bonus_button = navigator.date_change_button
    navigator.login_reward_button = navigator.date_change_button
    navigator.expired_conversion_button = navigator.date_change_button
    navigator.game_title_button = navigator.date_change_button
    navigator.game_title_ready_button = navigator.date_change_button
    navigator.game_update_button = navigator.date_change_button
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    navigator.save = lambda *args: 'date-stalled.png'
    with pytest.raises(NavigationError, match='逾時'):
        navigator.wait_for({'home'}, timeout=3)
    assert clicks == [(1116, 657)]


@pytest.mark.parametrize('heading,size,confirmation,accepted', [
    ('將下載新增檔案', ['下載：', '229.9MB'], ['OK'], True),
    ('將下載新增檔案', ['下載：16.0MB'], ['OK'], True),
    ('將下载新增檔案', ['下载：46.6MB'], ['OK'], True),
    ('將下載新增檔案', ['下載：'], ['OK'], False),
    ('將下載新增檔案', ['下載：229.9MB'], ['OK', 'OK'], False),
    ('購買項目', ['下載：229.9MB'], ['OK'], False),
])
def test_content_download_requires_heading_size_and_unique_confirmation(heading, size, confirmation, accepted):
    navigator = Navigator.__new__(Navigator)

    def text(observation, expected, roi):
        labels = {500: [heading], 535: size, 795: ['×取消'], 1035: confirmation}
        return [SimpleNamespace(text=word, box=(1100, 649, 33, 16)) for word in labels[roi[0]]]

    navigator.text = text
    assert (navigator.game_update_button(None) is not None) == accepted


@pytest.mark.parametrize('version,engine,buttons,accepted', [
    ('ver.1.2.101', 'CRIWARE', ['登入'], True),
    ('ver.1.2.101', '', ['登入'], False),
    ('invalid', 'CRIWARE', ['登入'], False),
    ('ver.1.2.101', 'CRIWARE', ['登入', '登入'], False)])
def test_game_entry_needs_version_engine_mark_and_unique_button(version, engine, buttons, accepted):
    navigator = Navigator.__new__(Navigator)
    def text(observation, expected, roi):
        words = [version] if roi[0] == 10 else [engine] if roi[0] == 1000 else buttons
        return [SimpleNamespace(text=word, box=(610, 648, 58, 30)) for word in words]
    navigator.text = text
    assert (navigator.game_title_button(None) is not None) == accepted


@pytest.mark.parametrize('label,accepted', [
    ('TAPTOSTART', True), ('TAP TO START', True), ('TAPTO START', True),
    ('ARTOSTA', False), ('TAPTORESTART', False), ('登入', False)])
def test_ready_title_ocr_spacing(label, accepted):
    navigator = Navigator.__new__(Navigator)
    navigator.game_title_header = lambda obs: True
    navigator.text = lambda obs, expected, roi: [SimpleNamespace(text=label, box=(551, 645, 173, 37))]
    assert navigator.game_title_ready_button(None) == ((127, 575, 2, 2) if accepted else None)


@pytest.mark.parametrize('title,hint,accepted', [
    ('夏日登入獎勵', '點擊空白處', True),
    ('LOGIN BONUS', '點擊繼續', True),
    ('紀念登錄禮', '點擊畫面領取', True),
    ('LOGIN BONUS', '購買', False),
    ('商店', '點擊繼續', False),
    ('BONUS', '點擊繼續', False)])
def test_generic_login_reward_uses_semantics_instead_of_illustration(title, hint, accepted):
    navigator = Navigator.__new__(Navigator)
    navigator.text = lambda observation, expected, roi, **kwargs: [SimpleNamespace(
        text=hint if roi[1] >= 550 else title, box=(560, 625, 180, 50))]
    assert (navigator.login_reward_button(None) is not None) == accepted


@pytest.mark.parametrize(('deadline', 'footer', 'accepted'), [
    ('●2026/11/16 22:59', '點擊繼續', True),
    ('14:39', '點擊繼續', False),
    ('2026/11/16 22:59', '購買', False),
])
def test_illustrated_login_reward_uses_deadline_and_fixed_continue_footer(deadline, footer, accepted):
    navigator = Navigator.__new__(Navigator)

    def text(observation, expected, roi, **kwargs):
        labels = {60: 'Illustrated greeting', 970: deadline, 589: footer}
        return [SimpleNamespace(text=labels[roi[0]])]

    navigator.text = text
    assert (navigator.login_reward_button(Observation(None, None, 0)) is not None) == accepted


def test_consecutive_different_login_rewards_of_same_layout_are_dismissed(monkeypatch):
    navigator = Navigator.__new__(Navigator)
    frames = iter([Observation('day1', 'login_reward', 0),
                   Observation('day1', 'login_reward', 0),
                   Observation('day2', 'login_reward', 0),
                   Observation(None, 'home', 0)])
    navigator.observe = lambda: next(frames)
    navigator.login_page_key = lambda observation: observation.image
    navigator.login_reward_button = lambda observation: (560, 625, 180, 50)
    clicks = []
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    monkeypatch.setattr(navigation.time, 'sleep', lambda seconds: None)
    assert navigator.wait_for({'home'}, stable_for=0).scene == 'home'
    assert clicks == [(650, 650), (650, 650)]


def test_unfamiliar_reward_art_after_login_uses_footer_without_title(monkeypatch):
    navigator = Navigator.__new__(Navigator)
    frames = iter([Observation(None, 'game_title_ready', 0),
                   Observation('new_art', None, 0), Observation('new_art', None, 0),
                   Observation(None, 'home', 0)])
    navigator.observe = lambda: next(frames)
    navigator.game_title_ready_button = lambda obs: (554, 652, 170, 23)
    navigator.login_page_key = lambda obs: obs.image
    navigator.login_continuation_button = lambda obs: (560, 625, 180, 50)
    clicks = []
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    monkeypatch.setattr(navigation.time, 'sleep', lambda seconds: None)
    assert navigator.wait_for({'home'}, stable_for=0).scene == 'home'
    assert clicks == [(639, 663), (650, 650)]


def test_game_title_login_and_tap_start_are_distinct_once_only_steps(monkeypatch):
    navigator = Navigator.__new__(Navigator)
    scenes = iter(['game_title', None, 'game_title_ready', 'home', 'home'])
    navigator.observe = lambda: Observation(None, next(scenes), 0)
    navigator.game_title_button = lambda observation: (610, 648, 58, 30)
    navigator.game_title_ready_button = lambda observation: (554, 652, 170, 23)
    clicks = []
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    monkeypatch.setattr(navigation.time, 'sleep', lambda seconds: None)
    assert navigator.wait_for({'home'}, stable_for=0).scene == 'home'
    assert clicks == [(639, 663), (639, 663)]


def test_reset_login_reward_chain_returns_home_without_repeated_confirmations(monkeypatch):
    navigator = Navigator.__new__(Navigator)
    frames = iter(['date_changed', 'holowork_get',
                   'login_bonus_standard', 'holowork_get', 'home', 'home'])
    navigator.observe = lambda: Observation(None, next(frames), 0)
    navigator.date_change_button = lambda observation: (1100, 649, 33, 16)
    navigator.received_reward_button = lambda observation: (540, 635, 200, 40)
    navigator.standard_login_bonus_button = lambda observation: (800, 580, 200, 55)
    clicks = []
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    monkeypatch.setattr(navigation.time, 'sleep', lambda seconds: None)
    assert navigator.wait_for({'home'}, stable_for=0).scene == 'home'
    assert clicks == [(1116, 657), (640, 655), (900, 607), (640, 655)]


def test_holowork_header_ocr_handles_changing_dispatch_background(tmp_path):
    root = Path(__file__).resolve().parents[1]
    navigator = Navigator(Context(['holowork']), root / 'resource', tmp_path)
    assert navigator.observe().scene == 'holowork'


def test_main_menu_requires_multiple_distinct_menu_labels(tmp_path):
    root = Path(__file__).resolve().parents[1]
    navigator = Navigator(Context(['個人檔案', '會員資格', '持有物', '其他']), root / 'resource', tmp_path)
    assert navigator.observe().scene == 'main_menu'


@pytest.mark.parametrize('scene,expected', [
    ('gifts', [{'main_menu', 'home'}, {'home'}]),
    ('multi_portal', [{'live_portal'}, {'home'}]),
    ('event_missions', [{'event_home', 'event_list', 'home'}, {'event_list', 'home'}, {'home'}])])
def test_nested_reward_pages_return_through_observed_parents(scene, expected):
    navigator = Navigator.__new__(Navigator)
    navigator.observe = lambda: Observation(None, scene, 0)
    navigator.vision = SimpleNamespace(match=lambda *args: None)
    clicks, destinations = [], []
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    def wait(scenes, **kwargs):
        destinations.append(scenes)
        scene = 'event_home' if 'event_home' in scenes else next(iter(scenes - {'home'} or scenes))
        return Observation(None, scene, 0)
    navigator.wait_for = wait
    assert navigator.to_home().scene == 'home'
    assert destinations == expected
    assert clicks == [(1223, 55)]*len(expected)


def test_gift_close_retries_once_only_if_still_on_the_gift_page():
    navigator = Navigator.__new__(Navigator)
    navigator.observe = lambda: Observation(None, 'gifts', 0)
    navigator.vision = SimpleNamespace(match=lambda *args: None)
    clicks = []
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))

    def wait(scenes, **kwargs):
        assert scenes == {'main_menu', 'home'}
        if len(clicks) == 1:
            raise NavigationError('first close did not register')
        return Observation(None, 'home', 0)

    navigator.wait_for = wait
    assert navigator.to_home().scene == 'home'
    assert clicks == [(1223, 55), (1223, 55)]


@pytest.mark.parametrize('scene', ['jump_setup', 'cooking_setup'])
@pytest.mark.parametrize('parent', ['home', 'minigame_portal'])
def test_minigame_back_accepts_direct_park_or_portal_without_retry(scene, parent):
    navigator = Navigator.__new__(Navigator)
    navigator.observe = lambda: Observation(None, scene, 0)
    navigator.vision = SimpleNamespace(match=lambda *args: None)
    clicks, destinations = [], []
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    def wait(scenes):
        destinations.append(scenes)
        actual = parent if len(destinations) == 1 else 'home'
        assert actual in scenes
        return Observation(None, actual, 0)
    navigator.wait_for = wait
    assert navigator.to_home().scene == 'home'
    assert destinations[0] == {'minigame_portal', 'home'}
    assert len(clicks) == (1 if parent == 'home' else 2)


def test_reward_overlay_requires_title_and_close_hint_on_any_background(tmp_path):
    root = Path(__file__).resolve().parents[1]
    navigator = Navigator(Context(['GET!', '點擊關閉']), root / 'resource', tmp_path)
    assert navigator.observe().scene == 'holowork_get'
    navigator = Navigator(Context(['GET!']), root / 'resource', tmp_path)
    assert navigator.observe().scene is None


@pytest.mark.parametrize('labels', [('empty', 'empty'), ('empty', 'unknown', 'empty', 'work')])
def test_holowork_requires_stable_empty_notice_before_early_return(tmp_path, monkeypatch, labels):
    root = Path(__file__).resolve().parents[1]
    nav = Navigator(Context([]), root / 'resource', tmp_path)
    frames = iter([Observation(None, 'home', 0)] +
                  [Observation(label, 'notifications', i) for i, label in enumerate(labels)])
    nav.observe = lambda: next(frames)
    nav.open_notifications = lambda: None
    nav.text = lambda menu, pattern, roi: ([SimpleNamespace(box=(40, 100, 40, 20))]
        if menu.image == ('empty' if '沒有通知' in pattern else 'work') else [])
    nav.save = lambda *args: 'empty.png'
    nav.wait_for = lambda *args, **kwargs: 'work'
    clicks = []
    nav.inputs = SimpleNamespace(click=lambda *args: clicks.append(args), pause=lambda _: None)
    times = iter([0, .1, .2, .9, 1, 1.7, 1.8])
    monkeypatch.setattr(navigation.time, 'monotonic', lambda: next(times))
    if labels[-1] == 'work':
        assert nav.to_holowork() == 'work'
        assert clicks == [(60, 110)]
    else:
        with pytest.raises(EntryUnavailable, match='沒有通知'):
            nav.to_holowork()
        assert not clicks


def test_no_completed_work_notification_skips_without_guessing_another_route(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    navigator = Navigator(Context([]), root / 'resource', tmp_path)
    frames = iter([Observation(None, 'home', 0), Observation(None, 'notifications', 0)])
    navigator.observe = lambda: next(frames)
    navigator.open_notifications = lambda: None
    navigator.text = lambda *args, **kwargs: []
    navigator.save = lambda *args: 'notification.png'
    clicks = []
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    times = iter([0, 10])
    monkeypatch.setattr(navigation.time, 'monotonic', lambda: next(times))
    with pytest.raises(EntryUnavailable):
        navigator.to_holowork()
    assert clicks == []


@pytest.mark.parametrize('after_first,expected_clicks', [('home', 2), ('main_menu', 1)])
def test_notifications_retry_only_from_observed_home(tmp_path, monkeypatch, after_first, expected_clicks):
    root = Path(__file__).resolve().parents[1]
    navigator = Navigator(Context([]), root / 'resource', tmp_path)
    now = [0.0]
    clicks = []
    home = Observation(None, 'home', 0)
    notifications = Observation(None, 'notifications', 0)
    navigator.to_home = lambda: home
    navigator.wait_for = lambda scenes, **kwargs: home if scenes == {'home'} else notifications
    navigator.observe = lambda: home if not clicks else (
        Observation(None, after_first, now[0]) if len(clicks) == 1 else notifications)
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args),
                                      pause=lambda seconds: now.__setitem__(0, now[0]+seconds))
    navigator.save = lambda *args: 'notification.png'
    monkeypatch.setattr(navigation.time, 'monotonic', lambda: now[0])
    if after_first == 'home':
        assert navigator.open_notifications() is notifications
    else:
        with pytest.raises(NavigationError, match='未確認通知面板'):
            navigator.open_notifications()
    assert clicks == [(260, 54)] * expected_clicks


def test_dialogue_footer_takes_priority_over_park_toolbar(tmp_path):
    root = Path(__file__).resolve().parents[1]
    navigator = Navigator(Context([]), root / 'resource', tmp_path)
    navigator.vision.scene = lambda _: 'home'
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    image[676:702, 982:1008] = (200, 140, 50)
    navigator.text = lambda *a: [SimpleNamespace(text='E')]
    assert navigator.interpret(image).scene == 'park_dialogue'
    navigator.text = lambda *a: []
    assert navigator.interpret(image).scene == 'home'
    navigator.text = lambda *a: [SimpleNamespace(text='E')]
    image[665:710, 975:1015] = (200, 140, 50)
    assert navigator.interpret(image).scene == 'home'


def test_title_loading_waits_for_park_without_a_blank_click(monkeypatch):
    navigator = Navigator.__new__(Navigator)
    scenes = iter(['game_title_loading', 'game_title_loading', 'home'])
    navigator.observe = lambda: Observation(None, next(scenes), 0)
    clicks = []
    navigator.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    original = navigator.wait_for
    navigator.wait_for = lambda scenes, *, timeout=None: original(scenes, timeout=timeout, stable_for=0)
    monkeypatch.setattr(navigation.time, 'sleep', lambda seconds: None)
    assert navigator.to_home().scene == 'home'
    assert not clicks

@pytest.mark.parametrize('footer,accepted', [('點擊繼續', True), ('購買', False)])
def test_login_title_with_only_compact_footer(footer, accepted):
    nav = Navigator.__new__(Navigator)
    def text(frame, expected, roi, **kwargs):
        if roi[1] == 30:
            return [SimpleNamespace(text='登入獎勵')]
        if roi == (589, 627, 103, 30) and kwargs.get('only_rec'):
            return [SimpleNamespace(text=footer)]
        return []
    nav.text = text
    assert bool(nav.login_reward_button(Observation(None, None, 0))) == accepted


@pytest.mark.parametrize('previous', ['main_menu', 'other_menu'])
@pytest.mark.parametrize('exit_label', ['結束遊戲', '结束遊戲'])
def test_other_menu_after_menu_transition_skips_login_probes(tmp_path, monkeypatch, previous, exit_label):
    context = Context(['客服諮詢', '標題畫面', exit_label])
    nav = Navigator(context, Path(__file__).resolve().parents[1] / 'resource', tmp_path)
    nav._last_known_scene = previous
    monkeypatch.setattr(nav, 'game_update_button', lambda _: pytest.fail('unrelated scan'))
    assert nav.observe().scene == 'other_menu'


@pytest.mark.parametrize('box,count', [((1080, 645, 48, 26), 2), ((1000, 620, 30, 20), 0)])
def test_other_cancel_rechecks_scene_and_position(box, count):
    pages = iter(['other_menu', 'other_menu', 'main_menu'])
    clicks = []
    nav = SimpleNamespace(wait_for=lambda *a, **kw: SimpleNamespace(scene=next(pages)),
                          text=lambda *a: [SimpleNamespace(box=box)],
                          inputs=SimpleNamespace(click=lambda *xy: clicks.append(xy)))
    assert Navigator.close_other_menu(nav).scene == 'main_menu'
    assert clicks == [(1104, 658)] * count


def test_other_cancel_stops_when_unresponsive():
    clicks = []
    nav = SimpleNamespace(wait_for=lambda *a, **kw: SimpleNamespace(scene='other_menu'),
                          text=lambda *a: [SimpleNamespace(box=(1080, 645, 48, 26))],
                          inputs=SimpleNamespace(click=lambda *xy: clicks.append(xy)),
                          save=lambda *a: 'evidence')
    with pytest.raises(NavigationError, match='evidence'):
        Navigator.close_other_menu(nav)
    assert len(clicks) == 3


def test_reopened_role_waits_for_two_consecutive_matching_names():
    nav = Navigator.__new__(Navigator)
    clicks = []
    nav.vision = SimpleNamespace(toolbar_icons=lambda _: [1, 2])
    nav.inputs = SimpleNamespace(click=lambda *xy: clicks.append(xy), pause=lambda _: None)
    names = iter(['彗星', '彗星', '亞綺·羅森塔爾', '彗星', '亞綺·羅森塔爾', '亞綺·羅森塔爾'])
    nav.capture_frame = lambda: next(names)
    nav.park_role_labels = lambda name: [SimpleNamespace(text=name, box=(338, 534, 155, 27))]
    nav.save = lambda *args: None
    labels = nav.open_park_roles(SimpleNamespace(scene='home', image=None), expected_role='亞綺')
    assert labels[0].text == '亞綺·羅森塔爾'
    assert next(names, None) is None
    assert clicks == [(234, 213)]


def test_other_menu_rejects_duplicate_labels(tmp_path):
    context = Context(['客服諮詢', '客服諮詢', '標題畫面'])
    nav = Navigator(context, Path(__file__).resolve().parents[1] / 'resource', tmp_path)
    nav._last_known_scene = 'main_menu'
    assert nav.observe().scene != 'other_menu'


@pytest.mark.parametrize('detected, direct, target', [
    (['禮物'], [], (78, 341)),
    ([], ['禮物'], (83, 313)),
    ([], ['邀請'], None),
    ([], [], None),
    ([], ['禮物', '禮物'], None),
    (['禮物', '禮物'], ['禮物'], None),
])
def test_main_menu_gift_label(monkeypatch, detected, direct, target):
    nav = object.__new__(Navigator)
    clicks, reads, waits = [], [], []
    menu = SimpleNamespace(scene='main_menu')
    clock = iter([0, 1, 10])
    monkeypatch.setattr(navigation, 'time', SimpleNamespace(monotonic=lambda: next(clock)))

    def wait(scenes, *, timeout):
        waits.append((scenes, timeout))
        return menu if scenes == {'main_menu'} else SimpleNamespace(scene='gifts')

    def read(frame, text, roi, *, only_rec=False):
        reads.append((roi, only_rec))
        return [SimpleNamespace(text=s, box=(60, 330, 36, 22)) for s in (direct if only_rec else detected)]

    nav.inputs = SimpleNamespace(click=lambda x, y: clicks.append((x, y)), pause=lambda _: None)
    nav.observe = lambda: menu
    nav.wait_for = wait
    nav.text = read
    args = ('main_menu', '^禮物$', 'gifts')
    roi = (20, 170, 170, 300)
    if target is None:
        with pytest.raises(NavigationError, match='未確認主選單禮物入口'):
            nav.click_text(*args, roi=roi)
        assert not clicks
    else:
        assert nav.click_text(*args, roi=roi).scene == 'gifts'
        assert clicks == [target]
        assert waits == [({'main_menu'}, 8), ({'gifts'}, 10)]
    assert reads == [(roi, False)] + ([] if detected else [((60, 330, 46, 27), True)])


@pytest.mark.parametrize('scene', [None, 'solo_setup'])
def test_unit_without_start_controls_is_not_solo_setup(tmp_path, scene):
    nav = Navigator(Context([]), Path(__file__).resolve().parents[1] / 'resource', tmp_path)
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    image[106:160, 1018:1228] = 255
    image[46:81, 97:191] = 255
    nav.vision.scene = lambda _: scene
    nav.text = lambda o, pattern, roi, **kwargs: [SimpleNamespace(text='Unit' if pattern == '^Unit$' else '推薦編組')]
    assert nav.interpret(image).scene == 'live_unit'
    nav.text = lambda o, pattern, roi, **kwargs: []
    assert not nav.live_unit_visible(Observation(image, scene, 0))
    nav.text = lambda o, pattern, roi, **kwargs: [SimpleNamespace(text='Unit')] if pattern == '^Unit$' else []
    assert not nav.live_unit_visible(Observation(image, scene, 0))
    image[46:81, 97:191] = 0
    nav.text = lambda *a, **kw: pytest.fail('missing title should skip OCR')
    assert not nav.live_unit_visible(Observation(image, scene, 0))


@pytest.mark.parametrize('path', [('multi_portal', 'live_portal', 'home'), ('main_menu', 'home')])
def test_startup_unit_returns_through_confirmed_parent(path):
    nav = object.__new__(Navigator)
    nav.observe = lambda: SimpleNamespace(scene='live_unit')
    steps = iter(path)
    calls = []

    def leave(source, destinations):
        target = next(steps)
        assert target in destinations
        calls.append(target)
        return SimpleNamespace(scene=target)

    nav.leave_menu = leave
    assert nav.wait_for({'home'}, timeout=5, startup=True).scene == 'home'
    assert tuple(calls) == path


@pytest.mark.parametrize('route', [('event_missions', 'event_list', 'home'), ('event_list', 'home'),
                                   ('raft_setup', 'home'), ('cooking_setup', 'home'), ('jump_setup', 'home')])
def test_startup_returns_from_known_menus(route):
    nav = Navigator.__new__(Navigator)
    scenes = iter(route)
    state = [next(scenes)]
    clicks = []
    def close(x, y):
        clicks.append((x, y))
        state[0] = next(scenes)
    nav.inputs = SimpleNamespace(click=close)
    nav.vision = SimpleNamespace(match=lambda *args: None)
    nav.observe = lambda: Observation(None, state[0], 0)
    assert nav.wait_for({'home'}, startup=True, timeout=3).scene == 'home'
    assert clicks == [(1223, 55)] * (len(route) - 1)


def test_login_banner_requires_cross_and_blurred_surroundings():
    import cv2
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[125:595, 220:1060:6] = 255
    icon = frame[83:146, 1057:1120]
    cv2.circle(icon, (31, 31), 31, (255, 255, 255), -1)
    cv2.circle(icon, (31, 31), 27, (255, 180, 50), 4)
    assert Navigator.login_banner_close(frame) is None
    for y in (22, 40):
        cv2.line(icon, (22, y), (40, 62-y), (255, 180, 50), 7)
    assert Navigator.login_banner_close(frame) == (1088, 114)
    frame[:, :200:6] = 255
    assert Navigator.login_banner_close(frame) is None


def test_stacked_login_banners_ignore_sparkle_and_do_not_reclick(monkeypatch):
    nav = Navigator.__new__(Navigator)
    frames = iter([Observation(np.full((720, 1280, 3), n, np.uint8), None, 0)
                   for n in (90, 93, 160, 90)] + [Observation(None, 'home', 0)])
    nav.observe = lambda: next(frames)
    nav.login_song_close = lambda obs: None
    nav.login_banner_close = lambda image: (1088, 114)
    nav.save = lambda *args: 'banner.png'
    clicks = []
    nav.inputs = SimpleNamespace(click=lambda *xy: clicks.append(xy), pause=lambda _: None)
    monkeypatch.setattr(navigation.time, 'sleep', lambda _: None)
    assert nav.wait_for({'home'}, startup=True, timeout=15, stable_for=0).scene == 'home'
    assert clicks == [(1088, 114), (1088, 114)]


@pytest.mark.parametrize('label,levels,expected', [
    ('點擊關閉', 'EASY NORMAL HARD EXPERT', (638, 668)),
    ('點按關閉', 'EASY NORMAL HARD EXPERT', (638, 668)),
    ('觀看MV', 'EASY NORMAL HARD EXPERT', None),
    ('點擊關閉', 'EASY HARD EXPERT', None)])
def test_login_song_requires_close_and_difficulty_row(label, levels, expected):
    nav = Navigator.__new__(Navigator)
    nav.text = lambda obs, pattern, roi: [SimpleNamespace(text=text, box=(592+i, 655, 93, 27))
                                          for i, text in enumerate([label] if roi[0] == 555 else levels.split())]
    assert nav.login_song_close(None) == expected


@pytest.mark.parametrize('cross', [False, True])
def test_achievement_uses_actual_cross_center(cross):
    import cv2
    frame = np.zeros((720, 1280, 3), np.uint8)
    cv2.circle(frame, (1042, 103), 27, (255, 160, 0), 4)
    if cross:
        for sign in (-1, 1):
            cv2.line(frame, (1033, 103-9*sign), (1051, 103+9*sign), (255, 160, 0), 7)
    nav = Navigator.__new__(Navigator)
    nav.text = lambda obs, pattern, roi: [SimpleNamespace(text=t) for t in (
        ['達成獎勵'] if roi[0] == 500 else ['HI-SCORE', '最大Combo', 'Full Combo'])]
    box = nav.live_achievement_button(Observation(frame, 'live_achievement', 0))
    assert box == ((1012, 73, 60, 60) if cross else None)


def test_login_banners_with_same_background_and_changed_content(monkeypatch):
    nav = Navigator.__new__(Navigator)
    first = np.full((720, 1280, 3), 90, np.uint8)
    second = first.copy()
    second[225:375, 320:600] = 210
    frames = iter([Observation(a, None, 0) for a in (first, first, second, second)]
                  + [Observation(None, 'home', 0)])
    nav.observe = lambda: next(frames)
    nav.login_song_close = lambda obs: None
    nav.login_banner_close = lambda image: (1088, 114)
    nav.save = lambda *args: 'banner.png'
    clicks = []
    nav.inputs = SimpleNamespace(click=lambda *xy: clicks.append(xy), pause=lambda _: None)
    monkeypatch.setattr(navigation.time, 'sleep', lambda _: None)
    assert nav.wait_for({'home'}, startup=True, timeout=15, stable_for=0).scene == 'home'
    assert clicks == [(1088, 114), (1088, 114)]

from collections import deque
import time
from types import SimpleNamespace

import pytest
import numpy as np
import cv2

from daily.contracts import AutoObservation, ResourceObservation, TaskConfig, TaskStatus
from daily.guarded_click import ClickRequest
from daily.live_validation import LiveBlocked, LiveState, LiveUnconfirmed
from daily.multiplayer import MultiplayerLiveRunner, RESULT_ORDER


def difficulty_frame(slot=3):
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    x = 741 + slot * 77
    cv2.rectangle(image, (x-36, 616), (x+36, 664), (255,)*3, -1)
    cv2.rectangle(image, (x-14, 630), (x+14, 650), (0,)*3, -1)
    return image


@pytest.mark.parametrize('budget, expected_rounds', [(6, 2), (3, 1)])
def test_each_multiplayer_rematch_requires_fresh_watchdog_and_auto_result(monkeypatch, budget, expected_rounds):
    events = []
    now = 100.0
    pages = deque(['portal', 'song', 'waiting', 'multi_ready', 'multi_ready', *RESULT_ORDER, 'replay',
                   'hidden_replay', 'replay', 'song', 'waiting', 'multi_ready', *RESULT_ORDER, 'replay'])
    button = SimpleNamespace(box=(100, 100, 10, 10))

    def capture(classify=False):
        nonlocal now
        captured_at = now
        now += 1.8 if classify else .05
        return SimpleNamespace(scene=pages.popleft(), captured_at=captured_at, image=difficulty_frame())

    monkeypatch.setattr('daily.multiplayer.read_setup_cost', lambda *_: 3)
    nav = SimpleNamespace(
        to_solo_setup=lambda: SimpleNamespace(scene='solo_setup'),
        to_multi_portal=lambda: SimpleNamespace(scene='portal'),
        observe=lambda **kw: capture(classify=not kw.get("multiplayer")), capture_frame=capture,
        inputs=SimpleNamespace(pause=lambda _: None, click=lambda *_: events.append('next')),
        save=lambda frame, label: label)
    monkeypatch.setattr('daily.multiplayer.read_energy_balance', lambda *_: ResourceObservation(9, 10))

    class Guard:
        def prepare(self):
            events.append('prepare')

        def check(self):
            pass

        def match(self, x, y, *, captured_at):
            # The worker may receive the request a fraction of a second after
            # button OCR. An extra global scene scan makes the replay stale.
            ClickRequest('test', 1, x, y, captured_at).check_fresh(now + .15)
            events.append('match')

        def observe(self, evidence):
            if not getattr(evidence, 'waiting_for_read', False):
                events.append(evidence.scene)

        def click(self, *args, **kwargs):
            events.append('auto_song')

        def close(self):
            events.append('close')

    runner = MultiplayerLiveRunner(nav, Guard)
    runner.match_button = lambda frame, *_: button if frame.scene == 'portal' else None
    def replay_button(frame):
        nonlocal now
        if frame.scene == 'replay':
            now += .25
            return button
        return None

    runner.replay_button = replay_button
    runner.automatic_song = lambda frame: button if frame.scene == 'song' else None
    runner.waiting = lambda frame: frame.scene == 'waiting'
    runner.result_page = lambda frame: (frame.scene, button)
    runner.controls.read_timer = lambda frame: 15

    unreadable_balance = True

    def start(config, remaining, *, auto_supervisor, observation, remaining_seconds):
        nonlocal unreadable_balance
        if unreadable_balance:
            unreadable_balance = False
            raise LiveUnconfirmed('目前畫面讀不到有效的 Live 體力')
        assert isinstance(auto_supervisor, Guard)
        auto_supervisor.observe(SimpleNamespace(scene='multi_ready'))
        assert remaining_seconds == 15 and observation.scene == 'multi_ready'
        assert remaining == budget - events.count('start') * 3
        events.append('start')
        return LiveState(AutoObservation(True, 9, 'multi_ready', 100), ResourceObservation(9, 10), 3, 3)

    runner.controls.start = start
    result = runner.run(TaskConfig('multi_live', rounds=2, multiplier=3, resource_budget=budget))
    assert result.completed_rounds == expected_rounds and not result.pending_round
    assert result.status == (TaskStatus.COMPLETE if expected_rounds == 2 else TaskStatus.SKIPPED)
    assert events == ['prepare', 'match', 'multi_song_select', 'auto_song', 'multi_waiting',
                      'multi_ready', 'start', 'close', *(['next'] * len(RESULT_ORDER))] * expected_rounds


def test_insufficient_multiplayer_energy_skips_before_match(monkeypatch):
    frame = SimpleNamespace(scene='multi_portal', captured_at=time.monotonic())
    nav = SimpleNamespace(to_solo_setup=lambda: frame)
    guard = SimpleNamespace(prepare=lambda: None, close=lambda: None)
    monkeypatch.setattr('daily.multiplayer.read_energy_balance', lambda *_: ResourceObservation(1, 10))
    result = MultiplayerLiveRunner(nav, lambda: guard).run(TaskConfig('multi_live', rounds=2, multiplier=5))
    assert result.status == TaskStatus.SKIPPED
    assert not result.pending_round and result.completed_rounds == 0
    assert '現有體力 1' in result.reason


def test_no_multiplayer_start_if_song_auto_setting_was_not_clicked():
    observation = SimpleNamespace(scene='multi_ready', captured_at=100.0)
    nav = SimpleNamespace(observe=lambda **kw: observation)
    guard = SimpleNamespace(check=lambda: None, observe=lambda _: None)
    runner = MultiplayerLiveRunner(nav, None)
    runner.controls.read_timer = lambda frame: 15
    runner.controls.start = lambda *args, **kwargs: pytest.fail('Started without clicking Auto song setting')
    with pytest.raises(RuntimeError, match='自動設定'):
        runner.ready(TaskConfig('multi_live', rounds=2, multiplier=3), 6, guard)


@pytest.mark.parametrize('auto_enabled', [True, False])
def test_late_ready_page_leaves_the_game_countdown_alone(auto_enabled):
    now = time.monotonic()
    frames = iter(SimpleNamespace(scene=scene, captured_at=now, image=difficulty_frame()) for scene in ('song_select', 'multi_ready'))
    events = []
    nav = SimpleNamespace(observe=lambda **kw: next(frames), inputs=SimpleNamespace(pause=lambda _: None),
                          recording=SimpleNamespace(mark=lambda event, **_: events.append(event)))
    guard = SimpleNamespace(check=lambda: None, observe=lambda sample: events.append(sample.scene),
                            click=lambda *_args, **_kwargs: events.append('auto_song'))
    runner = MultiplayerLiveRunner(nav, None)
    runner.automatic_song = lambda _: SimpleNamespace(box=(100, 100, 10, 10))
    runner.controls.read_timer = lambda frame: 5
    runner.controls.read = lambda frame: LiveState(
        AutoObservation(auto_enabled, 9, frame.scene, frame.captured_at), ResourceObservation(9, 10), 3)
    runner.controls.start = lambda *args, **kwargs: pytest.fail('Must let the game countdown finish')
    config = TaskConfig('multi_live', rounds=2, multiplier=3)
    if auto_enabled:
        assert runner.ready(config, 6, guard).effective_cost == 3
        assert events[-1] == 'multi_auto_countdown_verified'
    else:
        with pytest.raises(LiveBlocked, match='Auto'):
            runner.ready(config, 6, guard)
    assert events[:2] == ['multi_song_select', 'auto_song']


@pytest.mark.parametrize('slot', range(4))
def test_multiplayer_requires_visible_expert_before_decision(slot):
    frames = iter([SimpleNamespace(scene='song_select', captured_at=1),
                   SimpleNamespace(scene='multi_ready', captured_at=2, image=difficulty_frame(slot)),
                   SimpleNamespace(scene='multi_ready', captured_at=2.2, image=difficulty_frame(slot)),
                   SimpleNamespace(scene='multi_ready', captured_at=3, image=difficulty_frame(3))])
    button = SimpleNamespace(box=(700, 610, 100, 50))
    events = []
    nav = SimpleNamespace(observe=lambda **kw: next(frames), inputs=SimpleNamespace(pause=lambda _: None),
                          text=lambda *_: [button])
    guard = SimpleNamespace(check=lambda: None, observe=lambda _: None,
                            click=lambda x, y, **kw: events.append((x, y)))
    runner = MultiplayerLiveRunner(nav, None)
    runner.automatic_song = lambda _: button
    runner.controls.read_timer = lambda _: 20
    runner.controls.start = lambda *args, **kw: kw['observation'].captured_at
    started = runner.ready(TaskConfig('multi_live'), None, guard)
    assert started == (2 if slot == 3 else 3)
    assert events == [(750, 635)] + ([] if slot == 3 else [(972, 640)])


def test_difficulty_rejects_missing_or_ambiguous_selection():
    from daily.vision import selected_difficulty
    assert selected_difficulty(np.zeros((720, 1280, 3), np.uint8)) is None
    assert selected_difficulty(difficulty_frame(0) | difficulty_frame(3)) is None


def test_multiplayer_closes_verified_rewards_once_between_result_pages():
    scenes = iter(['auto', 'holowork_get', 'holowork_get', 'live_achievement', 'auto', 'rewards', 'replay'])
    clicks, confirmed = [], []
    nav = SimpleNamespace(observe=lambda: SimpleNamespace(scene=next(scenes)),
                          inputs=SimpleNamespace(click=lambda *xy: clicks.append(xy), pause=lambda _: None),
                          received_reward_button=lambda _: (600, 620, 80, 30),
                          live_achievement_button=lambda _: (1000, 60, 40, 40))
    runner = MultiplayerLiveRunner(nav, None)
    runner.replay_button = lambda frame: True if frame.scene == 'replay' else None
    runner.result_page = lambda frame: (frame.scene, SimpleNamespace(box=(1100, 640, 60, 30)))
    assert runner.finish_result(confirmed.append).scene == 'replay'
    assert len(confirmed) == 1
    assert clicks == [(1130, 655), (640, 635), (1020, 80), (1130, 655)]


def test_set_shared_energy_before_match(monkeypatch):
    calls = []
    nav = SimpleNamespace(to_solo_setup=lambda: object())
    monkeypatch.setattr('daily.multiplayer.read_energy_balance', lambda *_: ResourceObservation(3, 10))
    monkeypatch.setattr('daily.multiplayer.read_setup_cost', lambda *_: 2)
    monkeypatch.setattr('daily.multiplayer.EnergySettings.configure',
                        lambda self, *args, **kw: calls.append((args, kw)))
    MultiplayerLiveRunner(nav, None).prepare_energy(TaskConfig('multi_live', multiplier=3), 3)
    assert calls == [(('solo_live', 3, 3), {'required_cost': 3})]


def test_late_multiplayer_score_and_stalled_achievement(monkeypatch):
    clock = [0]
    clicks = []
    confirmed = []
    frames = iter([(0, None), (660, 'group'), (661, 'auto'), (662, 'live_achievement'),
                   (663, 'live_achievement'), (666, 'live_achievement'), (670, 'live_achievement'),
                   (672, 'replay')])

    def observe():
        clock[0], scene = next(frames)
        return SimpleNamespace(scene=scene)

    monkeypatch.setattr('daily.multiplayer.time', SimpleNamespace(monotonic=lambda: clock[0]))
    nav = SimpleNamespace(observe=observe, inputs=SimpleNamespace(
        click=lambda *xy: clicks.append((clock[0], xy)), pause=lambda _: None),
        live_achievement_button=lambda _: (1000, 60, 40, 40))
    runner = MultiplayerLiveRunner(nav, None)
    runner.replay_button = lambda frame: True if frame.scene == 'replay' else None
    runner.result_page = lambda frame: (frame.scene, SimpleNamespace(box=(1100, 640, 60, 30)))
    assert runner.finish_result(confirmed.append).scene == 'replay'
    assert len(confirmed) == 1
    assert clicks == [(660, (1130, 655)), (661, (1130, 655)), (662, (1020, 80)), (666, (1020, 80))]


def test_interrupted_group_requires_all_slots_and_one_active_score():
    positions = [155, 390, 625, 860, 1095]
    lost = [SimpleNamespace(text='已中斷', box=(x - 30, 180, 60, 20)) for x in positions if x != 390]
    scores = [SimpleNamespace(text='01340077', box=(305, 545, 170, 32))]
    nav = SimpleNamespace(text=lambda _, pattern, roi: scores if roi[1] == 539 else lost)
    runner = MultiplayerLiveRunner(nav, None)
    assert runner.group_scores(None)
    scores[0].text = '00000000'
    assert not runner.group_scores(None)
    scores[0].text = '01340077'
    lost[-1] = lost[0]
    assert not runner.group_scores(None)


def test_star_transition_has_no_input_and_accepts_late_scores(monkeypatch):
    from daily.multiplayer import settlement_stars
    image = np.zeros((720, 1280, 3), np.uint8)
    assert not settlement_stars(image)
    image[30:60, 30:60] = 255
    image[400:] = (64, 49, 10)
    assert settlement_stars(image)
    clock, clicks, confirmed = [0], [], []
    frames = iter([(400, None), (402, None), (404, None), (940, None), (941, 'auto'), (942, 'replay')])

    def observe():
        clock[0], scene = next(frames)
        return SimpleNamespace(scene=scene, image=None if scene else image)

    monkeypatch.setattr('daily.multiplayer.time', SimpleNamespace(monotonic=lambda: clock[0]))
    nav = SimpleNamespace(observe=observe, inputs=SimpleNamespace(
        click=lambda *xy: clicks.append(clock[0]), pause=lambda _: None))
    runner = MultiplayerLiveRunner(nav, None)
    runner.replay_button = lambda frame: True if frame.scene == 'replay' else None
    runner.result_page = lambda frame: (frame.scene, SimpleNamespace(box=(1100, 640, 60, 30)))
    assert runner.finish_result(confirmed.append).scene == 'replay'
    assert len(confirmed) == 1 and clicks == [941]


@pytest.mark.parametrize('failure', [True, False])
def test_obstruction_rechecks_and_restores_window(monkeypatch, failure):
    moves, clicks, confirmed = [], [], []
    scenes = iter(['group', 'group', 'auto', 'replay'])
    nav = SimpleNamespace(recording=SimpleNamespace(hwnd=1, mark=lambda *a, **kw: None),
                          _placement='original', observe=lambda: SimpleNamespace(scene=next(scenes)),
                          inputs=SimpleNamespace(check=lambda: None, stopping=lambda: False,
                                                 click=lambda *xy: clicks.append(xy), pause=lambda _: None))
    runner = MultiplayerLiveRunner(nav, None)
    runner.replay_button = lambda frame: True if frame.scene == 'replay' else None
    runner.result_page = lambda frame: (frame.scene, SimpleNamespace(box=(1100, 640, 60, 30)))

    def obstruction(*xy):
        if moves and failure:
            raise RuntimeError('interrupted')
        return (False, None) if moves else (True, SimpleNamespace(left=0))

    runner.obstruction = obstruction
    monkeypatch.setattr('daily.multiplayer.restore_game_window', lambda hwnd, pos, stop: moves.append(pos))
    if failure:
        with pytest.raises(RuntimeError, match='interrupted'):
            runner.finish_result(confirmed.append)
        assert not clicks and not confirmed
    else:
        assert runner.finish_result(confirmed.append).scene == 'replay'
        assert len(confirmed) == 1 and len(clicks) == 2
    assert moves == [SimpleNamespace(left=0), 'original']


@pytest.mark.parametrize('foreground,covered,clear_left,expected', [
    (False, True, True, 'wait'), (True, False, True, 'clear'),
    (True, True, False, 'wait'), (True, True, True, 'shift')])
def test_result_point_requires_visible_destination(monkeypatch, foreground, covered, clear_left, expected):
    from contextlib import nullcontext
    from daily import window_placement as wp
    current = wp.WindowPlacement(208, 29, 2263, 1273)
    left = wp.WindowPlacement(0, 29, 2263, 1273)

    def position(hwnd, ref):
        ref._obj.x += 216
        return True

    def hit(point):
        return 1 if (clear_left if point.x < 2100 else not covered) else 2

    methods = dict(GetForegroundWindow=lambda: 1 if foreground else 2,
                   ClientToScreen=position, WindowFromPoint=hit,
                   MonitorFromWindow=lambda *a: 1, GetMonitorInfoW=lambda *a: True)
    monkeypatch.setattr(wp.ctypes, 'WinDLL', lambda *a, **kw: None, raising=False)
    monkeypatch.setattr(wp, '_physical_pixels', lambda user: nullcontext())
    monkeypatch.setattr(wp, '_identity', lambda *a: 1)
    monkeypatch.setattr(wp, '_read_placement', lambda *a: current)
    monkeypatch.setattr(wp, '_api', lambda user, name, *args: methods[name])
    result = wp.settlement_obstruction(1, current, 1147, 653)
    assert result == {'wait': (True, None), 'clear': (False, None), 'shift': (True, left)}[expected]

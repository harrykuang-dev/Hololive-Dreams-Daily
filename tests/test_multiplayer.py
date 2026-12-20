from collections import deque
import time
from types import SimpleNamespace

import pytest

from daily.contracts import AutoObservation, ResourceObservation, TaskConfig, TaskStatus
from daily.guarded_click import ClickRequest
from daily.live_validation import LiveBlocked, LiveState, LiveUnconfirmed
from daily.multiplayer import MultiplayerLiveRunner, RESULT_ORDER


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
        return SimpleNamespace(scene=pages.popleft(), captured_at=captured_at)

    nav = SimpleNamespace(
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
    assert result.status == (TaskStatus.COMPLETE if expected_rounds == 2 else TaskStatus.FAILED)
    assert events == ['prepare', 'match', 'multi_song_select', 'auto_song', 'multi_waiting',
                      'multi_ready', 'start', 'close', *(['next'] * len(RESULT_ORDER))] * expected_rounds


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
    frames = iter(SimpleNamespace(scene=scene, captured_at=now) for scene in ('song_select', 'multi_ready'))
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

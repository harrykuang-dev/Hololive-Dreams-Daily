from collections import deque
from types import SimpleNamespace

import pytest

from daily.auto_deadline import CountdownObservation
from daily.contracts import AutoObservation, ResourceObservation, TaskConfig, TaskStatus
from daily.live_validation import LiveState
from daily.multiplayer import MultiplayerLiveRunner, RESULT_ORDER


@pytest.mark.parametrize('budget, expected_rounds', [(6, 2), (3, 1)])
def test_each_multiplayer_rematch_requires_fresh_watchdog_and_auto_result(monkeypatch, budget, expected_rounds):
    events = []
    pages = deque([page for number in range(2) for page in
                   ('portal' if number == 0 else 'replay', 'song', 'waiting', 'multi_ready',
                    *RESULT_ORDER, 'replay')])
    button = SimpleNamespace(box=(100, 100, 10, 10))

    def observe():
        return SimpleNamespace(scene=pages.popleft(), captured_at=100.0)

    nav = SimpleNamespace(
        to_multi_portal=lambda: SimpleNamespace(scene='portal'), observe=observe,
        inputs=SimpleNamespace(pause=lambda _: None, click=lambda *_: events.append('next')),
        save=lambda frame, label: label)
    monkeypatch.setattr('daily.multiplayer.read_energy_balance', lambda *_: ResourceObservation(9, 10))

    class Guard:
        def prepare(self):
            events.append('prepare')

        def check(self):
            pass

        def match(self, *args, **kwargs):
            events.append('match')

        def observe(self, evidence):
            events.append(evidence.scene)

        def click(self, *args, **kwargs):
            events.append('auto_song')

        def close(self):
            events.append('close')

    runner = MultiplayerLiveRunner(nav, Guard)
    runner.match_button = lambda frame, *_: button if frame.scene == 'portal' else None
    runner.replay_button = lambda frame: button if frame.scene == 'replay' else None
    runner.automatic_song = lambda frame: button if frame.scene == 'song' else None
    runner.waiting = lambda frame: frame.scene == 'waiting'
    runner.result_page = lambda frame: (frame.scene, button)
    runner.controls.read_countdown = lambda frame: CountdownObservation('multi_ready', 100, True, 9, 15)
    runner.controls.read_timer = lambda frame: 15

    def start(config, remaining, *, auto_supervisor, observation, remaining_seconds):
        assert isinstance(auto_supervisor, Guard)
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
    nav = SimpleNamespace(observe=lambda: observation)
    guard = SimpleNamespace(check=lambda: None, observe=lambda _: None)
    runner = MultiplayerLiveRunner(nav, None)
    runner.controls.read_countdown = lambda frame: CountdownObservation('multi_ready', 100, True, 9, 15)
    runner.controls.start = lambda *args, **kwargs: pytest.fail('Started without clicking Auto song setting')
    with pytest.raises(RuntimeError, match='自動設定'):
        runner.ready(TaskConfig('multi_live', rounds=2, multiplier=3), 6, guard)

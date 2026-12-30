from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from daily import cycle
from daily.contracts import ResourceObservation, TaskConfig, TaskResult, TaskStatus
from daily.navigation import NavigationError


START = datetime.fromisoformat('2026-12-31T04:10:00+08:00')


def test_cycle_daily_and_refill(tmp_path):
    def plan(target):
        action = cycle.CycleAction(target, tmp_path)
        assert action.record and action.work_round == target
        steps = []
        for name, override in action.tasks():
            steps.append(action.step)
            action.finished = True
        return steps

    first = plan(START)
    assert first == ['start', 'work', 'home', 'role', 'gifts', 'leader', 'solo', 'cards',
                     'cook', 'jump', 'multi', 'rewards', 'drain_live', 'drain_jump', 'end']
    assert plan(START + timedelta(hours=8)) == ['start', 'work', 'home', 'drain_live', 'drain_jump', 'end']
    assert plan(START + timedelta(days=1)) == first
    assert len(set(cycle.ROLES)) == 54


def test_cycle_checks_previous(tmp_path):
    root = tmp_path / 'daily/results'
    root.mkdir(parents=True)
    for status, pending in [('running', False), ('failed', True)]:
        (root / 'a.json').write_text(json.dumps({'result': {'status': status, 'pending_round': pending}}))
        with pytest.raises(NavigationError):
            cycle.check_previous(tmp_path)
    (root / 'b.json').write_text(json.dumps({'result': {'status': 'complete'}}))
    cycle.check_previous(tmp_path)


@pytest.mark.parametrize('value', range(12))
def test_cycle_split(value):
    solo, multi = cycle.split_live(value)
    assert solo + multi == min(value, 10)
    assert 0 <= multi <= solo <= 5 and solo - multi <= 1


def test_cycle_requires_repeat_reading(monkeypatch):
    frame = SimpleNamespace(scene='solo_setup')
    nav = SimpleNamespace(observe=lambda: frame, inputs=SimpleNamespace(pause=lambda _: None),
                          recording=SimpleNamespace(mark=lambda *a, **kw: None))
    values = iter([8, 2, 2])
    monkeypatch.setattr(cycle, 'read_energy_balance', lambda *_: ResourceObservation(next(values), 10))
    assert cycle.stable_energy(nav, frame, 'solo_setup') == 2
    with pytest.raises(NavigationError):
        cycle.stable_energy(nav, frame, 'jump_setup')


def test_cycle_jump_budget(tmp_path, monkeypatch):
    action = cycle.CycleAction(START, tmp_path)
    action.step = 'drain_jump'
    amounts = iter([52, 22, 8])
    calls = []
    monkeypatch.setattr(cycle, 'stable_energy', lambda *_: next(amounts))

    def run(self, nav, config, **kw):
        calls.append((config.multiplier, config.resource_budget))
        return TaskResult(TaskStatus.COMPLETE, 'ok', 1)

    monkeypatch.setattr(cycle.RunDailyTask, 'execute', run)
    nav = SimpleNamespace(to_minigame_setup=lambda _: None)
    result = action.perform(nav, TaskConfig('jump_rope'), None)
    assert result.completed_rounds == 2
    assert calls == [(2, 30), (1, 15)]

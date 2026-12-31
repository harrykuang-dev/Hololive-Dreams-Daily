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


@pytest.mark.parametrize('reserved,repeat', [(False, False), (False, True), (True, False)])
def test_work_login_recovery_only_once_before_collection(tmp_path, monkeypatch, reserved, repeat):
    action = cycle.CycleAction(START, tmp_path)
    action.step = 'work'
    calls = []
    key = cycle.work_round_key(START, START)
    nav = SimpleNamespace(
        daily_attempts=SimpleNamespace(clock=lambda: START, attempted_tasks=lambda: {key} if reserved else set()),
        inputs=SimpleNamespace(release_all=lambda: calls.append('release')),
        recording=SimpleNamespace(mark=lambda *args, **kw: None),
        wait_for=lambda scenes, timeout, startup: calls.append((scenes, startup)))

    def run(self, navigator, config, **kw):
        calls.append('work')
        if calls.count('work') == 1 or repeat:
            raise cycle.SessionDisplaced('notice.png')
        return TaskResult(TaskStatus.COMPLETE, 'ok')

    monkeypatch.setattr(cycle.RunDailyTask, 'execute', run)
    if reserved or repeat:
        with pytest.raises(cycle.SessionDisplaced):
            action.perform(nav, TaskConfig('holowork'), None)
    else:
        assert action.perform(nav, TaskConfig('holowork'), None).status == TaskStatus.COMPLETE
    assert calls == (['work'] if reserved else ['work', 'release', ({'home'}, True), 'work'])


def test_multiplayer_preflight_failure_keeps_reserved_energy_for_resume(tmp_path, monkeypatch):
    action = cycle.CycleAction(START, tmp_path)
    action.step = 'solo'
    monkeypatch.setattr(cycle, 'stable_energy', lambda *_: 9)
    nav = SimpleNamespace(to_solo_setup=lambda: None)
    monkeypatch.setattr(cycle.RunDailyTask, 'execute', lambda *a, **kw: TaskResult(TaskStatus.COMPLETE, 'ok'))
    action.perform(nav, TaskConfig('solo_live'), None)
    for name, _ in action.tasks():
        if name == 'multi_live':
            break
        action.finished = True
    marker = action.folder / 'multi'
    assert not marker.exists()
    resumed = cycle.CycleAction(START + timedelta(hours=2), tmp_path)
    assert resumed.multi == 4
    assert 'multi_live' in [name for name, _ in resumed.tasks()]

    def play(self, navigator, config, *, progress):
        assert config.resource_budget == config.multiplier == 4
        progress(TaskResult(TaskStatus.RUNNING, 'matching', pending_round=True))
        assert not marker.exists()
        progress(TaskResult(TaskStatus.RUNNING, 'result', 1))
        assert marker.exists()
        return TaskResult(TaskStatus.COMPLETE, 'done', 1)

    resumed.step = 'multi'
    monkeypatch.setattr(cycle.RunDailyTask, 'execute', play)
    resumed.perform(nav, TaskConfig('multi_live'), lambda value: None)
    assert 'multi_live' not in [name for name, _ in cycle.CycleAction(START, tmp_path).tasks()]

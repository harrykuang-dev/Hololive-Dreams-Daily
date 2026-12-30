from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from agent.scheduled import ROOT, claim_slot, game_window, queue, wait_until
from daily.navigation import Navigator, NavigationError, Observation
from daily.calendar import holowork_slot


@pytest.mark.parametrize('utc,expected', [
    ('19:59', 'holowork_afternoon'), ('20:00', 'holowork'),
    ('07:59', 'holowork'), ('08:00', 'holowork_afternoon')])
def test_work_slots(utc, expected):
    assert holowork_slot(datetime.fromisoformat(f'2026-12-27T{utc}:00+00:00')) == expected


def test_wait_rechecks_early_wake_and_does_not_delay_late_start():
    sleeps = []
    wait_until(610, iter([540, 570, 609, 610]).__next__, sleeps.append)
    assert sleeps == [15, 15, 1]
    wait_until(610, lambda: 611, lambda _: pytest.fail())


def test_once_per_slot_and_no_rollover(tmp_path):
    target = datetime.fromisoformat('2026-12-27T04:10:00+08:00')
    claim_slot(tmp_path, target, target)
    with pytest.raises(FileExistsError):
        claim_slot(tmp_path, target, target + timedelta(seconds=1))
    with pytest.raises(ValueError):
        claim_slot(tmp_path, target, target + timedelta(days=1))


def test_single_steam_launch_and_reuse():
    calls = []
    window = SimpleNamespace(class_name='UnityWndClass', window_name='hololive-Dreams', hwnd=12)
    find = iter([[], [], [window]]).__next__
    assert game_window(find, calls.append, sleep=lambda _: None) == 12
    assert game_window(lambda: [window], calls.append) == 12
    assert calls == ['steam://rungameid/4282500']
    with pytest.raises(RuntimeError):
        game_window(lambda: [window, window], calls.append)


def test_saved_live_options(tmp_path):
    directory = tmp_path / 'config/instances'
    directory.mkdir(parents=True)
    (tmp_path / 'interface.json').write_bytes((ROOT / 'interface.json').read_bytes())
    rows = [{'name': 'fishing', 'default_check': False}]
    for name in ('solo_live', 'multi_live'):
        options = [{'name': name + '_' + key, 'data': {key: value}}
                   for key, value in dict(rounds='1', multiplier='5', resource_budget='').items()]
        options.append({'name': name + '_entry_only', 'index': 0})
        rows.append(dict(name=name, default_check=True, option=options))
    (directory / 'default.json').write_text(json.dumps(dict(TaskItems=rows)))
    assert queue(tmp_path, False) == [('connect', {})]
    tasks = queue(tmp_path, True)
    assert [name for name, _ in tasks] == ['connect', 'solo_live', 'multi_live']
    for name, values in tasks[1:]:
        for key, expected in [('rounds', '1'), ('multiplier', '5'), ('entry_only', False)]:
            assert values[f'DailyConfig_{name}_{key}']['custom_action_param'][key] == expected


def test_startup_rejects_active_round():
    nav = Navigator.__new__(Navigator)
    nav.observe = lambda: Observation(None, 'multi_ready', 0)
    with pytest.raises(NavigationError):
        nav.wait_for({'home'}, startup=True, timeout=1)


def test_role_grid_needs_unique_name_and_preview():
    label = SimpleNamespace(text='彗星', box=(1134, 270, 44, 26))
    assert Navigator.park_role_position([label], '彗星') == (1156, 206)
    for labels in ([], [label, label], [SimpleNamespace(text='彗星', box=(1134, 630, 44, 26))]):
        with pytest.raises(NavigationError):
            Navigator.park_role_position(labels, '彗星')
    assert not Navigator.park_role_selected([label], '彗星')
    assert Navigator.park_role_selected([SimpleNamespace(text='星街彗星', box=(380, 534, 80, 25))], '彗星')
    for name in ('亞綺・羅森塔爾', '亞綺 · 羅森塔爾', '亞綺.羅森塔爾'):
        assert Navigator.park_role_selected([SimpleNamespace(text=name, box=(340, 534, 150, 25))], '亞綺')
    assert not Navigator.park_role_selected([SimpleNamespace(text='亞綺其他', box=(340, 534, 150, 25))], '亞綺')


@pytest.mark.parametrize('scene,count', [('song_select', 2), ('home', 1), (None, 1), ('multi_ready', 1)])
def test_menu_retry_only_on_same_screen(scene, count):
    nav = Navigator.__new__(Navigator)
    clicks = []
    nav.inputs = SimpleNamespace(click=lambda *args: clicks.append(args))
    nav.observe = lambda: Observation(None, scene, 0)
    calls = iter([False, True])

    def wait(*args, **kwargs):
        if not next(calls):
            raise NavigationError('timeout')
        return Observation(None, 'home', 1)

    nav.wait_for = wait
    if scene == 'multi_ready':
        with pytest.raises(NavigationError):
            nav.leave_menu('song_select', {'home'})
    else:
        assert nav.leave_menu('song_select', {'home'}).scene == 'home'
    assert clicks == [(1223, 55)] * count


def test_round_work_preserves_slot_and_blocks_duplicate(tmp_path, monkeypatch):
    from daily import actions
    from daily.calendar import DailyAttempts, DailyUnavailable, work_round_key
    first = datetime.fromisoformat('2026-12-30T05:21:14+08:00')
    second = first + timedelta(hours=5)
    now = second + timedelta(minutes=2)
    ledger = DailyAttempts(tmp_path, clock=lambda: now)
    ledger.reserve('holowork').finish(evidence='morning')
    def run(self, *, before_change):
        before_change()
        before_change()
        return SimpleNamespace(evidence='dispatched')
    monkeypatch.setattr(actions.HoloWorkRunner, 'run', run)
    nav = SimpleNamespace(daily_attempts=ledger)
    action = actions.RunDailyTask()
    action.work_round = first
    action.run_holowork(nav, lambda _: None)
    with pytest.raises(DailyUnavailable):
        action.run_holowork(nav, lambda _: None)
    action.work_round = second
    action.run_holowork(nav, lambda _: None)
    assert set(ledger.completed_tasks()) == {
        'holowork', work_round_key(first, now), work_round_key(second, now)}
    for invalid in (first - timedelta(hours=2), now + timedelta(seconds=1)):
        with pytest.raises(DailyUnavailable):
            work_round_key(invalid, now)


def test_round_work_without_collection_does_not_reserve(tmp_path, monkeypatch):
    from daily import actions
    from daily.calendar import DailyAttempts
    now = datetime.fromisoformat('2026-12-30T15:04:23+08:00')
    ledger = DailyAttempts(tmp_path, clock=lambda: now)
    monkeypatch.setattr(actions.HoloWorkRunner, 'run', lambda self, **kw: SimpleNamespace(evidence='working'))
    action = actions.RunDailyTask()
    action.work_round = now
    action.run_holowork(SimpleNamespace(daily_attempts=ledger), lambda _: None)
    assert not ledger.attempted_tasks()

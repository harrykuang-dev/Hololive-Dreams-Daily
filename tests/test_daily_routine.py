from types import SimpleNamespace

import pytest

from daily import actions, live
from daily.calendar import DailyAttempts
from daily.contracts import ResourceObservation, TaskConfig, TaskResult, TaskStatus


@pytest.mark.parametrize('resume_steps', [None, ['holowork', 'park_gifts', 'cooking']])
def test_routine_handles_only_the_requested_tasks(tmp_path, monkeypatch, resume_steps):
    tasks = []
    ledger = DailyAttempts(tmp_path)
    ledger.reserve('lottery').finish(evidence='lottery.png')
    nav = SimpleNamespace(daily_attempts=ledger, recording=None,
                          observe=lambda: SimpleNamespace(scene='notifications'),
                          inputs=SimpleNamespace(check=lambda: None),
                          to_daily_missions=lambda: tasks.append('missions'),
                          to_home=lambda: tasks.append('home'))
    action = actions.RunDailyTask()

    def execute(navigator, options, *, progress):
        tasks.append(options.task)
        assert options.strategy == 'aggressive'
        keys = next(keys for task, _, keys in actions.DAILY_STEPS if task == options.task)
        for key in set(keys) - set(ledger.completed_tasks()):
            ledger.reserve(key).finish(evidence=f'{key}.png')
        return TaskResult(TaskStatus.COMPLETE, 'done')

    class Cooking:
        def __init__(self, *args):
            pass

        def run(self, config, *, required_cost, daily_ledger):
            assert (config.task, config.rounds, config.multiplier, config.resource_budget) == ('cooking', 3, 1, 90)
            assert required_cost == 30 and daily_ledger is ledger
            tasks.append('cooking')
            return TaskResult(TaskStatus.COMPLETE, 'done', 3)

    class Live:
        def __init__(self, *args):
            pass

        def run(self, config, *, drain):
            assert config.task == 'solo_live' and config.resource_budget == 10 and drain
            tasks.append('solo_live')
            return TaskResult(TaskStatus.COMPLETE, 'done', 1)

    class Rewards:
        def __init__(self, *args):
            pass

        def run(self, *, missions_and_gifts_only):
            assert missions_and_gifts_only
            tasks.append('rewards')
            return TaskResult(TaskStatus.COMPLETE, 'done', 1)

    monkeypatch.setattr(action, 'execute', execute)
    monkeypatch.setattr(actions, 'CookingRunner', Cooking)
    monkeypatch.setattr(actions, 'SoloLiveRunner', Live)
    monkeypatch.setattr(actions, 'RewardsRunner', Rewards)
    result = action.run_routine(nav, TaskConfig('daily_routine', strategy='aggressive'), lambda _: None,
                                resume_steps=resume_steps)
    assert result.status == TaskStatus.COMPLETE
    if resume_steps:
        assert result.completed_rounds == 3
        assert tasks == ['holowork', 'park_gifts', 'cooking', 'home']
    else:
        assert result.completed_rounds == 6
        assert tasks == ['holowork', 'park_gifts', 'high_low', 'cooking', 'solo_live', 'missions', 'rewards', 'home']


@pytest.mark.parametrize(('observed', 'expected_multipliers', 'status'), [
    ([10, 5, 5, 0], [5, 5], TaskStatus.COMPLETE),
    ([8, 3, 3, 0], [5, 3], TaskStatus.COMPLETE),
    ([5, 0], [5], TaskStatus.COMPLETE),
    ([0], [], TaskStatus.COMPLETE),
    ([5, 5], [5], TaskStatus.SKIPPED),
    ([10, 6, 6], [5], TaskStatus.SKIPPED),
    ([11], [], TaskStatus.SKIPPED),
])
def test_daily_solo_uses_current_balance_and_requires_observed_zero(
        monkeypatch, observed, expected_multipliers, status):
    setup = SimpleNamespace(scene='solo_setup')
    nav = SimpleNamespace(to_solo_setup=lambda: setup, observe=lambda: setup, save=lambda *_: 'proof.png')
    runner = live.SoloLiveRunner(nav)
    balances = iter(observed)
    current = None

    def stable_balance(_):
        nonlocal current
        current = ResourceObservation(next(balances), max(10, observed[0]))
        return setup, current

    runner.stable_balance = stable_balance
    runner.wait_auto_result = lambda: object()
    runner.finish_result = lambda _: setup
    multipliers = []

    class Energy:
        def __init__(self, nav):
            pass

        def configure(self, task, multiplier, budget, *, required_cost):
            assert task == 'solo_live' and required_cost == multiplier <= budget
            multipliers.append(multiplier)

    monkeypatch.setattr(live, 'EnergySettings', Energy)
    runner.controls.start = lambda config, *args, **kwargs: SimpleNamespace(
        effective_cost=config.multiplier, resource=current)
    result = runner.run(TaskConfig('solo_live', rounds=10, resource_budget=10), drain=True)
    assert result.status == status
    assert multipliers == expected_multipliers


@pytest.mark.parametrize('done,entry,expected', [
    ('none', False, ['park_gifts', 'lottery']),
    ('gifts', False, ['lottery']),
    ('lottery', False, ['park_gifts']),
    ('both', False, []),
    ('none', True, ['park_gifts', 'lottery']),
])
def test_combined_park_task(tmp_path, monkeypatch, done, entry, expected):
    ledger = DailyAttempts(tmp_path)
    gifts = [place.key for place in actions.GIFT_PLACES]
    if done in ('gifts', 'both'):
        for key in gifts:
            ledger.reserve(key).finish(evidence='gift.png')
    if done in ('lottery', 'both'):
        ledger.reserve('lottery').finish(evidence='scratch.png')
    nav = SimpleNamespace(daily_attempts=ledger, inputs=SimpleNamespace(check=lambda: None))
    calls = []

    def run(self, config):
        calls.append(config.task)
        assert config.entry_only == entry
        if entry:
            return TaskResult(TaskStatus.ENTRY_VERIFIED, 'entry')
        keys = gifts if config.task == 'park_gifts' else ['lottery']
        for key in keys:
            ledger.reserve(key).finish(evidence='done.png')
        return TaskResult(TaskStatus.COMPLETE, 'done', len(keys))

    monkeypatch.setattr(actions.ParkRunner, 'run', run)
    result = actions.RunDailyTask().execute(nav, TaskConfig('park_gifts', entry_only=entry))
    assert calls == expected
    assert result.status == (TaskStatus.ENTRY_VERIFIED if entry else TaskStatus.COMPLETE)
    assert result.completed_rounds == (0 if entry else sum(3 if k == 'park_gifts' else 1 for k in calls))
    assert ledger.attempted_tasks() == (set() if entry else set(gifts + ['lottery']))


def test_recorded_work_round_satisfies_routine_without_blocking_next_round(tmp_path):
    ledger = DailyAttempts(tmp_path)
    ledger.reserve('holowork_round_100').finish(evidence='dispatch')
    nav = SimpleNamespace(daily_attempts=ledger, recording=None, inputs=SimpleNamespace(check=lambda: None),
                          to_home=lambda: None)
    result = actions.RunDailyTask().run_routine(nav, TaskConfig('daily_routine'), lambda _: None,
                                                resume_steps=['holowork'])
    assert result.status == TaskStatus.COMPLETE and result.completed_rounds == 1
    ledger.reserve('holowork_round_200')

from types import SimpleNamespace

import pytest

from daily import rewards
from daily.inputs import Cancelled
from daily.rewards import RewardView, RewardsRunner
from daily.navigation import NavigationError


def make_runner(monkeypatch, views):
    clicks, progress = [], []
    nav = SimpleNamespace(
        text=lambda *a, **kw: [],
        inputs=SimpleNamespace(click=lambda *xy: clicks.append(xy), pause=lambda _: None),
        save=lambda *args: 'evidence.png',
        received_reward_button=lambda observation: (600, 650, 100, 30))
    runner = RewardsRunner(nav, progress.append)
    sequence = iter(views)
    runner.read = lambda *args: next(sequence, views[-1])
    ticks = iter(i*.2 for i in range(2000))
    monkeypatch.setattr(rewards.time, 'monotonic', lambda: next(ticks))
    return runner, clicks, progress


def view(page='daily', state='claimable'):
    return RewardView(object(), page, state, (1000, 620, 150, 30))


def test_disabled_button_never_clicked(monkeypatch):
    runner, clicks, progress = make_runner(monkeypatch, [view(state='empty')])
    runner.collect('daily')
    assert not clicks and not progress and runner.claimed == 0


def test_claim_not_repeated_without_positive_confirmation(monkeypatch):
    runner, clicks, progress = make_runner(monkeypatch, [view()])
    with pytest.raises(NavigationError, match='未再次點擊'):
        runner.collect('daily')
    assert clicks == [(1075, 635)]
    assert progress[-1].pending_round and runner.claimed == 0


def test_wrong_page_with_shared_header_cannot_authorize_claim(monkeypatch):
    runner, clicks, _ = make_runner(monkeypatch, [view(page='pass')])
    def cancel_wait(_):
        raise Cancelled('cancelled while still on the wrong reward page')

    runner.nav.inputs.pause = cancel_wait
    with pytest.raises(Cancelled):
        runner.collect('daily')
    assert not clicks


def test_reward_popup_is_closed_only_once(monkeypatch):
    runner, clicks, progress = make_runner(monkeypatch, [view()]*4 + [view(None, 'get')]*4
                                          + [view(state='empty')]*8)
    runner.collect('daily')
    assert clicks == [(1075, 635), (650, 665)]
    assert runner.claimed == 1 and not progress[-1].pending_round


def test_persistent_get_rechecks_close_without_reclaiming(monkeypatch):
    runner, clicks, _ = make_runner(monkeypatch, [view('achievements')]*4
        + [view(None, 'get')]*9 + [view('achievements', 'empty')]*8)
    runner.collect('achievements')
    assert clicks == [(1075, 635), (650, 665), (650, 665)]
    assert runner.claimed == 1


@pytest.mark.parametrize('has_close', [False, True])
def test_stuck_get_bounds_close_attempts(monkeypatch, has_close):
    runner, clicks, _ = make_runner(monkeypatch, [view()]*4 + [view(None, 'get')])
    if not has_close:
        runner.nav.received_reward_button = lambda observation: None
    with pytest.raises(NavigationError, match='未再次點擊'):
        runner.collect('daily')
    assert clicks == [(1075, 635)] + [(650, 665)] * (3 if has_close else 0)
    assert runner.claimed == 0


def test_direct_mission_points_confirmation_without_get_popup(monkeypatch):
    runner, clicks, _ = make_runner(monkeypatch, [view()]*4 + [view(state='empty')]*8)
    runner.collect('daily')
    assert clicks == [(1075, 635)] and runner.claimed == 1


def test_delayed_get_interrupts_transient_empty_claim_page(monkeypatch):
    runner, clicks, progress = make_runner(monkeypatch, [view('achievements')]*4
        + [view('achievements', 'empty'), view(None, 'get')]
        + [view('achievements', 'empty')]*8)
    runner.collect('achievements')
    assert clicks == [(1075, 635), (650, 665)]
    assert runner.claimed == 1 and not progress[-1].pending_round


@pytest.mark.parametrize('total', [3554, 3563, None])
def test_next_achievement_batch_needs_proven_progress(monkeypatch, total):
    page = view('achievements')
    first = view('achievements')
    runner, clicks, _ = make_runner(monkeypatch, [first]*4 + [view(None, 'get')]*2 + [page]*16
                                   + [view('achievements', 'empty')]*8)
    runner.achievement_count = lambda v: 3554 if v is first else total
    runner.collect('achievements')
    assert clicks.count((1075, 635)) == (2 if total == 3563 else 1)

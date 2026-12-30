from types import SimpleNamespace

import pytest

from daily.high_low_worker import play
from daily.high_low import HighLowRunner
from daily.calendar import DailyAttempts, DailyUnavailable
from daily.contracts import ConfigurationError, TaskConfig, TaskStatus
from daily.navigation import NavigationError


@pytest.mark.parametrize('strategy,mode,opening,reason', [
    ('conservative', 'legacy', 19_800, 'cap'), ('aggressive', 'phased', 500, 'phases'),
])
def test_high_low_strategy_uses_pinned_completion(strategy, mode, opening, reason):
    events = []
    bot = SimpleNamespace(safe_click=lambda *args: events.append('click'), load_daily_stage=lambda: 3)
    selected = mode
    amount = 400

    def upstream(*, mode, notify):
        assert mode == selected
        notify('stats', {'coins': opening})
        assert bot.bot_running
        bot.safe_click(1, 2)
        notify('stats', {'coins': opening + amount})
        assert bot.bot_running
        notify('credit', {'amount': amount})
        assert bot.bot_running is (strategy == 'aggressive')

    bot.auto_play_loop = upstream
    result = play(bot, strategy, cancelled=lambda: False,
                  publish=lambda *a, **k: events.append('settled'),
                  verify_window=lambda: events.append('window'))
    assert result == {'credited': amount, 'wins': 1, 'reason': reason}
    assert events == ['window', 'click', 'settled']


def test_high_low_choice_keeps_cursor_off_arrow_on_ties():
    clicks = []
    bot = SimpleNamespace(safe_click=lambda *args: clicks.append(args) or True,
                          load_daily_stage=lambda: 3)

    def upstream(*, mode, notify):
        notify('state', {'state': 'HIGH_LOW'})
        for y in (484, 633, 633):
            assert bot.safe_click(1574, y, 215, 68)
        notify('state', {'state': 'RESULT'})
        assert bot.safe_click(1574, 633, 215, 68)

    bot.auto_play_loop = upstream
    play(bot, 'aggressive', cancelled=lambda: False, publish=lambda *a, **k: None,
         verify_window=lambda: None)
    assert clicks == [(1674, 484, 215, 68), (1674, 633, 215, 68),
                      (1674, 633, 215, 68), (1574, 633, 215, 68)]


def test_high_low_rejects_arrow_outside_table_buttons():
    bot = SimpleNamespace(safe_click=lambda *args: pytest.fail('Unexpected click'))

    def upstream(*, mode, notify):
        notify('state', {'state': 'HIGH_LOW'})
        bot.safe_click(100, 633, 0, 0)

    bot.auto_play_loop = upstream
    with pytest.raises(RuntimeError, match='outside verified'):
        play(bot, 'conservative', cancelled=lambda: False, publish=lambda *a, **k: None,
             verify_window=lambda: None)


def test_high_low_never_accepts_unconfirmed_credit():
    def upstream(*, mode, notify):
        notify('stats', {'coins': 100})
        notify('credit', {'amount': 400})

    bot = SimpleNamespace(auto_play_loop=upstream, safe_click=lambda: None)
    with pytest.raises(RuntimeError, match='Unverified'):
        play(bot, 'conservative', cancelled=lambda: False, publish=lambda *a, **k: None,
             verify_window=lambda: None)
    assert not bot.bot_running


def test_high_low_guard_blocks_click_on_window_change_even_if_upstream_swallows_error():
    original = lambda *a: pytest.fail('Input reached the wrong window')
    bot = SimpleNamespace(safe_click=original)

    def upstream(*, mode, notify):
        try:
            bot.safe_click(1, 2)
        except RuntimeError:
            pass

    def lost_window():
        raise RuntimeError('Window changed')

    bot.auto_play_loop = upstream
    with pytest.raises(RuntimeError, match='Window changed'):
        play(bot, 'conservative', cancelled=lambda: False, publish=lambda *a, **k: None,
             verify_window=lost_window)
    assert not bot.bot_running and bot.safe_click is original


@pytest.mark.parametrize('start_from_prompt', [False, True])
@pytest.mark.parametrize('table_opens', [False, True])
def test_high_low_waits_for_stable_control_and_bounds_retries_without_reading_dialogue(
        monkeypatch, start_from_prompt, table_opens):
    clock = [0.]
    monkeypatch.setattr('daily.high_low.time.monotonic', lambda: clock[0])
    entry = SimpleNamespace(scene='home', image='entry')
    foreign = SimpleNamespace(scene='park_dialogue', image='gift')
    dialogue = SimpleNamespace(scene='park_dialogue', image='high_low')
    table = SimpleNamespace(scene=None, image='table')
    events = []
    observations = iter([entry, foreign, dialogue] if start_from_prompt else [dialogue, dialogue])

    def observe():
        return next(observations, table if table_opens and clock[0] >= 3 else dialogue)

    def text(observation, pattern, roi):
        assert observation is entry and pattern == '^比大小$'
        return [object()]

    def pause(seconds):
        clock[0] += seconds
        assert clock[0] < 25

    nav = SimpleNamespace(observe=observe, text=text,
        vision=SimpleNamespace(
            match=lambda image, name: SimpleNamespace(box=(980, 674, 74, 32)),
            find_all=lambda image, name, **kwargs: [object()] if image == 'high_low' else []),
        inputs=SimpleNamespace(key=lambda key, duration: events.append(('key', key, clock[0])),
                               click=lambda *xy: events.append(('click', xy, clock[0])),
                               pause=pause),
        save=lambda *args: None)
    runner = HighLowRunner(nav, None, None)
    runner.table = lambda observation: observation is table
    if table_opens:
        runner.open_table()
    else:
        with pytest.raises(NavigationError, match='未投注'):
            runner.open_table()
    if start_from_prompt:
        assert events.pop(0) == ('key', 0x45, 0)
    assert len(events) == ((1 if start_from_prompt else 2) if table_opens else 4)
    assert all(action == 'click' and button == (1038, 690) for action, button, _ in events)
    assert all(right[2]-left[2] >= 2.5 for left, right in zip(events, events[1:]))


@pytest.mark.parametrize('final_screen', [True, False])
def test_already_attempted_high_low_can_only_close_verified_result(final_screen):
    nav = SimpleNamespace(daily_attempts=SimpleNamespace(attempted_tasks=lambda: {'high_low'}),
                          observe=lambda: SimpleNamespace(scene='home'), save=lambda *args: 'home.png')
    runner = HighLowRunner(nav, None, None)
    runner.finished_button = lambda _: (930, 610, 300, 75) if final_screen else None
    events = []
    runner.leave_table = lambda: events.append('close_only')
    if final_screen:
        result = runner.run(TaskConfig('high_low'))
        assert result.status == TaskStatus.COMPLETE and result.completed_rounds == 0
        assert events == ['close_only']
    else:
        with pytest.raises(DailyUnavailable):
            runner.run(TaskConfig('high_low'))
        assert not events


@pytest.mark.parametrize('count, footer, scene, allowed', [
    (1, True, 'park_dialogue', True), (1, True, None, True), (0, True, 'park_dialogue', False),
    (2, True, 'park_dialogue', False), (1, False, 'park_dialogue', False), (1, True, 'home', False),
])
def test_random_dialogue_needs_host_and_footer(count, footer, scene, allowed):
    nav = SimpleNamespace(park_dialogue_footer=lambda frame: footer, vision=SimpleNamespace(
        match=lambda *args: None, find_all=lambda *a, **kw: [object()] * count))
    runner = HighLowRunner(nav, None, None)
    assert bool(runner.dialogue_button(SimpleNamespace(scene=scene, image='random'))) is allowed


def test_random_exit_advances_only_stable_host_dialogue():
    clicks = []
    frames = iter(['foreign', 'dialogue', 'transition', 'dialogue', 'dialogue', 'home'])
    nav = SimpleNamespace(observe=lambda: SimpleNamespace(scene=next(frames)),
                          high_low_idle_table=lambda _: None, wait_for=lambda *a, **kw: 'home',
                          inputs=SimpleNamespace(pause=lambda _: None, click=lambda *xy: clicks.append(xy)))
    runner = HighLowRunner(nav, None, None)
    runner.finished_button = lambda _: None
    runner.dialogue_button = lambda frame: (1038, 690) if frame.scene == 'dialogue' else None
    assert runner.leave_table() == 'home'
    assert clicks == [(1038, 690)]


@pytest.mark.parametrize('won', [True, False])
def test_single_hand_leaves_after_settlement_before_next_bet(won):
    clicks = []
    bot = SimpleNamespace(safe_click=lambda action: clicks.append(action) or True)

    def upstream(*, mode, notify):
        assert mode == 'legacy'
        notify('stats', {'coins': 400})
        notify('state', {'state': 'START_BET'})
        bot.safe_click('wager')
        notify('state', {'state': 'HOLD_CARDS'})
        bot.safe_click('replace')
        notify('state', {'state': 'RESULT' if won else 'FAIL'})
        notify('stats', {'coins': 600 if won else 400})
        notify('credit' if won else 'failed', {'amount': 200} if won else {})
        bot.safe_click('confirm')
        notify('state', {'state': 'START_BET'})
        bot.safe_click('second')

    bot.auto_play_loop = upstream
    result = play(bot, 'single', cancelled=lambda: False, publish=lambda *a, **kw: None, verify_window=lambda: None)
    assert clicks == ['wager', 'replace', 'confirm']
    assert result == {'credited': 200 if won else 0, 'wins': int(won), 'reason': 'single'}


def test_single_hand_refuses_double_click_on_stalled_bet():
    clicks = []
    bot = SimpleNamespace(safe_click=lambda action: clicks.append(action) or True)

    def upstream(*, mode, notify):
        notify('stats', {'coins': 0})
        notify('state', {'state': 'START_BET'})
        bot.safe_click('wager')
        bot.safe_click('second')

    bot.auto_play_loop = upstream
    with pytest.raises(RuntimeError, match='second wager'):
        play(bot, 'single', cancelled=lambda: False, publish=lambda *a, **kw: None, verify_window=lambda: None)
    assert clicks == ['wager']


def test_one_hand_reserves_exclusively_without_completing_daily_strategy(tmp_path):
    assert TaskConfig.parse({'task': 'high_low', 'strategy': 'single'}).strategy == 'single'
    with pytest.raises(ConfigurationError):
        TaskConfig.parse({'task': 'daily_routine', 'strategy': 'single'})
    ledger = DailyAttempts(tmp_path)
    attempt = ledger.reserve('high_low')
    with pytest.raises(DailyUnavailable):
        ledger.reserve('high_low')
    attempt.finish_hand(evidence='stopped.png')
    assert 'high_low' not in ledger.attempted_tasks()
    assert list(ledger.completed_tasks()) == [attempt.path.stem]
    assert ledger.reserve('high_low').record['state'] == 'pending'


def test_stop_before_next_bet_without_credit(monkeypatch):
    clock = [0]
    monkeypatch.setattr('daily.high_low_worker.time.monotonic', lambda: clock[0])
    def upstream(*, mode, notify):
        notify('stats', {'coins': 0})
        clock[0] = 1621
        notify('state', {'state': 'HIGH_LOW'})
        notify('failed', {})
        notify('state', {'state': 'START_BET'})
        pytest.fail('Another wager')
    bot = SimpleNamespace(safe_click=lambda: None, auto_play_loop=upstream)
    result = play(bot, 'conservative', cancelled=lambda: False, publish=lambda *a, **kw: None,
                  verify_window=lambda: None)
    assert result['reason'] == 'time_budget'
    assert result['credited'] == 0


def test_steady_credits_allow_long_session_until_cap(monkeypatch):
    clock = [0]
    monkeypatch.setattr('daily.high_low_worker.time.monotonic', lambda: clock[0])
    def upstream(*, mode, notify):
        notify('stats', {'coins': 0})
        for coins in range(400, 20001, 400):
            clock[0] += 60
            notify('stats', {'coins': coins})
            notify('credit', {'amount': 400})
            if coins < 20000:
                notify('state', {'state': 'START_BET'})
                assert bot.bot_running
        assert not bot.bot_running
    bot = SimpleNamespace(safe_click=lambda: None, auto_play_loop=upstream)
    result = play(bot, 'conservative', cancelled=lambda: False, publish=lambda *a, **kw: None,
                  verify_window=lambda: None)
    assert result == {'credited': 20000, 'wins': 50, 'reason': 'cap'}
    assert clock[0] == 3000


def test_high_low_runner_requires_v142_flip_tracker(tmp_path):
    python = tmp_path / 'runtime/modules/python.exe'
    python.parent.mkdir(parents=True)
    python.write_text('', encoding='utf-8')
    auto_bot = tmp_path / 'upstream/holodori/components/high_low/auto_bot.py'
    auto_bot.parent.mkdir(parents=True)
    auto_bot.write_text('', encoding='utf-8')
    nav = SimpleNamespace(daily_attempts=SimpleNamespace(attempted_tasks=lambda: set()))
    runner = HighLowRunner(nav, tmp_path, tmp_path / 'data')
    with pytest.raises(ConfigurationError, match='執行環境'):
        runner.run(TaskConfig('high_low'))


def test_high_low_pinned_flip_tracker_cashes_out_unknown_flip_and_guards_stacking(monkeypatch):
    from pathlib import Path
    import importlib.util
    import sys
    high_low_dir = (Path(__file__).resolve().parents[1] / 'upstream/holodori/components/high_low').resolve()
    monkeypatch.setitem(sys.modules, 'poker_core', SimpleNamespace(JOKER_ID=52))
    spec = importlib.util.spec_from_file_location('holodori_flip_tracker', high_low_dir / 'flip_tracker.py')
    flip_tracker = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, flip_tracker)
    spec.loader.exec_module(flip_tracker)

    ref_rect = (420, 350, 260, 370)
    new_rect = (760, 350, 260, 370)
    assert flip_tracker.has_unstacked_pair([ref_rect, new_rect])
    assert not flip_tracker.has_unstacked_pair([ref_rect])

    tracker = flip_tracker.FlipTracker(ref_rect, started_at=1.0)
    recognizer = SimpleNamespace(
        _card_face_score=lambda frame, rect: 0.95,
        recognize_card=lambda frame, rect: SimpleNamespace(
            card_id=6,
            rank='8',
            suit='H',
            rank_score=0.92,
            rank_margin=0.25,
            suit_score=0.9,
        ),
    )
    assert tracker.observe(object(), 1.04, state='HIGH_LOW', rects=[ref_rect, new_rect], recognizer=recognizer) is None
    confirmed = tracker.observe(object(), 1.08, state='HIGH_LOW', rects=[ref_rect, new_rect], recognizer=recognizer)
    assert confirmed is not None
    assert confirmed.status == 'confirmed'
    assert confirmed.value == 8
    assert confirmed.confirmed_frames == 2

    counter = SimpleNamespace(get_best_choice_and_rate=lambda value: ('low', 0.5))
    first_round = flip_tracker.evaluate_legacy_challenge(
        1000,
        400,
        800,
        is_first_round=True,
        flip_result=None,
        counter=counter,
    )
    assert first_round.action == 'challenge'
    unknown = flip_tracker.FlipReadResult('unknown', None, None, '', 0, 'timeout', 1200.0)
    normal_unknown = flip_tracker.evaluate_legacy_challenge(
        1000,
        1400,
        2800,
        is_first_round=False,
        flip_result=unknown,
        counter=counter,
    )
    assert normal_unknown.action == 'cashout'
    assert normal_unknown.reason == 'unknown_flip_cashout'
    sprint_unknown = flip_tracker.evaluate_legacy_challenge(
        19800,
        1400,
        2800,
        is_first_round=False,
        flip_result=unknown,
        counter=counter,
    )
    assert sprint_unknown.action == 'challenge'
    assert sprint_unknown.reason == 'sprint_chase_10k'


@pytest.mark.parametrize('strategy,opening,amount,reason', [
    ('single', 1000, 1400, 'single'),
    ('conservative', 19000, 1400, 'cap'),
])
def test_high_low_worker_settles_unknown_flip_cashout(strategy, opening, amount, reason):
    clicks = []
    bot = SimpleNamespace(safe_click=lambda *args: clicks.append(args) or True)

    def upstream(*, mode, notify):
        assert mode == 'legacy'
        notify('stats', {'coins': opening})
        notify('state', {'state': 'START_BET'})
        assert bot.safe_click(960, 820, 0, 0)
        notify('state', {'state': 'HIGH_LOW'})
        assert bot.safe_click(1574, 484, 0, 0)
        notify('state', {'state': 'ASK_CHALLENGE'})
        assert bot.safe_click(810, 740, 0, 0)
        notify('state', {'state': 'RESULT'})
        notify('stats', {'coins': opening + amount})
        notify('credit', {'amount': amount})
        if bot.bot_running:
            notify('state', {'state': 'START_BET'})
            bot.safe_click(960, 820, 0, 0)

    bot.auto_play_loop = upstream
    result = play(bot, strategy, cancelled=lambda: False, publish=lambda *a, **kw: None, verify_window=lambda: None)
    assert result == {'credited': amount, 'wins': 1, 'reason': reason}
    assert clicks == [(960, 820, 0, 0), (1674, 484, 0, 0), (810, 740, 0, 0)]


@pytest.mark.parametrize('reason', ['phases', 'time_budget'])
def test_partial_strategy_keeps_cap_open(tmp_path, reason):
    ledger = DailyAttempts(tmp_path)
    attempt = ledger.reserve('high_low')
    attempt.finish_session(evidence='table.png', reason=reason)
    assert attempt.record['stop_reason'] == reason
    assert 'high_low' not in ledger.completed_tasks()
    assert 'high_low' not in ledger.attempted_tasks()
    ledger.reserve('high_low').finish(evidence='cap.png')
    assert 'high_low' in ledger.completed_tasks()


def test_cap_takes_priority_over_phase_completion():
    def play_round(*, mode, notify):
        notify('stats', {'coins': 19800})
        notify('stats', {'coins': 20200})
        notify('credit', {'amount': 400})
    bot = SimpleNamespace(safe_click=lambda *args: True, load_daily_stage=lambda: 3,
                          auto_play_loop=play_round)
    assert play(bot, 'aggressive', cancelled=lambda: False, publish=lambda *a, **k: None,
                verify_window=lambda: None)['reason'] == 'cap'


def test_limit_requires_actual_screen_even_after_counter_reaches_cap(monkeypatch):
    frames = iter(['ordinary', 'loading', 'result', 'result', 'ordinary'])
    saved = []
    nav = SimpleNamespace(observe=lambda: next(frames), inputs=SimpleNamespace(pause=lambda _: None),
                          save=lambda *args: saved.append(args))
    runner = HighLowRunner(nav, None, None)
    runner.finished_button = lambda frame: frame == 'result'
    assert runner.verify_limit('single') == ('ordinary', 'single')
    assert runner.verify_limit('cap') == ('result', 'cap')
    assert runner.verify_limit('phases') == ('result', 'cap')
    ticks = iter([0, 9])
    monkeypatch.setattr('daily.high_low.time.monotonic', lambda: next(ticks))
    with pytest.raises(NavigationError):
        runner.verify_limit('cap')
    assert saved == [('ordinary', 'high-low-limit-unconfirmed')]

"""Session policy around the pinned High & Low gameplay loop."""
import time


DAILY_COIN_CAP = 20_000
NO_CREDIT_TIMEOUT = 30 * 60
BETTING_WINDOW = NO_CREDIT_TIMEOUT - 3 * 60


def play(bot, strategy, *, cancelled, publish, verify_window):
    """Use the pinned module's settlement and strategy completion rules."""
    class HandComplete(Exception):
        pass

    mode = {'conservative': 'legacy', 'aggressive': 'phased', 'single': 'legacy'}[strategy]
    single = strategy == 'single'
    stop_betting = time.monotonic() + BETTING_WINDOW
    settled = False
    betting = False
    guessing = False
    wagered = False
    baseline = None
    coins = 0
    credited = wins = 0
    reason = None
    click_error = None
    original_click = bot.safe_click

    def guarded_click(*args):
        nonlocal click_error, wagered
        try:
            if single and betting and wagered:
                raise RuntimeError('High & Low refused a second wager')
            if cancelled():
                raise InterruptedError('High & Low cancelled')
            verify_window()
            if guessing:
                x, y, left, top = args
                if not (1540 <= x <= 1610 and (465 <= y <= 505 or 613 <= y <= 654)):
                    raise RuntimeError('High & Low choice outside verified buttons')
                args = (x + 100, y, left, top)
            posted = original_click(*args)
            if single and betting and posted:
                wagered = True
            return posted
        except Exception as error:
            click_error = error
            bot.bot_running = False
            raise

    def notify(kind, values):
        nonlocal stop_betting
        nonlocal baseline, coins, credited, wins, reason, settled, betting, guessing
        if cancelled():
            bot.bot_running = False
            raise InterruptedError('High & Low cancelled')
        if kind == 'daily_reset':
            raise RuntimeError('High & Low game day changed during play')
        if kind == 'state':
            guessing = values.get('state') == 'HIGH_LOW'
            if not single and values.get('state') == 'START_BET' and settled:
                if time.monotonic() >= stop_betting:
                    reason = 'time_budget'
                    raise HandComplete
                settled = False
        if single and kind == 'state':
            betting = values.get('state') == 'START_BET'
            if betting and settled:
                reason = 'single'
                raise HandComplete
        if kind in ('credit', 'failed'):
            if single and (not wagered or settled):
                raise RuntimeError('Unexpected High & Low settlement')
            settled = True
        if kind == 'stats':
            coins = values.get('coins')
            if type(coins) is not int or coins < 0:
                raise RuntimeError('Invalid High & Low daily accounting')
            if baseline is None:
                baseline = coins
                if coins >= DAILY_COIN_CAP:
                    reason = 'cap'
                    bot.bot_running = False
            elif coins < baseline:
                raise RuntimeError('High & Low coin balance regressed')
        elif kind == 'credit':
            amount = values.get('amount')
            if type(amount) is not int or amount <= 0 or coins != baseline + credited + amount:
                raise RuntimeError('Unverified High & Low settlement')
            stop_betting = time.monotonic() + BETTING_WINDOW
            credited += amount
            wins += 1
            publish('running', phase='settled', coins=coins, credited=credited, wins=wins)
            if coins >= DAILY_COIN_CAP:
                reason = 'cap'
                bot.bot_running = False
        elif kind == 'failed':
            publish('running', phase='round_failed', credited=credited, wins=wins)

    try:
        bot.safe_click = guarded_click
        bot.bot_running = True
        bot.auto_play_loop(mode=mode, notify=notify)
    except HandComplete:
        pass
    finally:
        bot.bot_running = False
        bot.safe_click = original_click
    if click_error is not None:
        raise click_error
    if cancelled():
        raise InterruptedError('High & Low cancelled')
    if reason is None and mode == 'phased' and bot.load_daily_stage() == 3:
        reason = 'phases'
    if reason is None:
        raise RuntimeError('High & Low ended without a verified strategy result or game limit')
    return {'credited': credited, 'wins': wins, 'reason': reason}


def wait_for_table(bot, cancelled, *, timeout=20):
    deadline = time.monotonic() + timeout
    previous = None
    while time.monotonic() < deadline:
        if cancelled():
            raise InterruptedError('High & Low cancelled')
        frame, _, _ = bot.capture_game_window()
        state = bot.detect_game_state(frame) if frame is not None else None
        if state == previous == 'START_BET':
            return state
        previous = state
        time.sleep(.2)
    raise RuntimeError('High & Low table did not reach a verified idle state')

"""One upstream module per process; no module imports occur during parent startup."""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daily.contracts import TaskConfig
from daily.processes import parent_alive, publish_status
from daily.worker_start import wait_for_start


def stop_probe(shortcut, get_state):
    modifiers, key = shortcut
    get_state(key)

    def pressed():
        state = get_state(key)
        return bool(state & 0x8001) and all(get_state(mod) & 0x8000 for mod in modifiers)

    return pressed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--status', type=Path, required=True)
    parser.add_argument('--stop', type=Path, required=True)
    parser.add_argument('--job-id', required=True)
    parser.add_argument('--parent-pid', type=int, required=True)
    parser.add_argument('--module-root', type=Path, required=True)
    args = parser.parse_args()
    config = TaskConfig.parse(json.loads(args.config.read_text(encoding='utf-8')))
    if config.task not in ('fishing', 'jump_rope', 'cooking', 'high_low', 'puka_puka'):
        raise ValueError('Unsupported module')
    source = (args.module_root / config.task).resolve()
    if not source.is_dir(): raise FileNotFoundError(source)
    sys.path[:0] = [str(source.resolve()), str(source.resolve().parents[1])]
    os.chdir(source)
    stop_key = 'Insert'
    pressed = lambda: False
    if (source.resolve().parents[1] / 'holodori/physical_keys.py').is_file():
        from holodori.settings import load_settings
        from holodori.physical_keys import parse_stop_hotkey
        import win32api
        stop_key = load_settings()['stop_key']
        pressed = stop_probe(parse_stop_hotkey(stop_key), win32api.GetAsyncKeyState)
    hotkey_stop = threading.Event()
    stopped = threading.Event()
    finished = threading.Event()
    stop_hooks = []
    def publish(state, **extra):
        value = {'schema_version': 1, 'job_id': args.job_id,
                 'module': config.task, 'state': state,
                 'utc': datetime.now(timezone.utc).isoformat(), **extra}
        publish_status(args.status, value)
    def monitor():
        next_check = 0
        while not finished.wait(.01):
            now = time.monotonic()
            if pressed():
                hotkey_stop.set()
            else:
                if now < next_check:
                    continue
                next_check = now + .1
                if not args.stop.exists() and parent_alive(args.parent_pid):
                    continue
            if not finished.is_set():
                stopped.set()
                for hook in tuple(stop_hooks): hook()
                return
    threading.Thread(target=monitor, daemon=True).start()
    publish('loading')
    try:
        if pressed() or args.stop.exists() or not parent_alive(args.parent_pid):
            stopped.set()
        if stopped.is_set():
            publish('cancelled')
            return 2
        if config.task == 'puka_puka':
            from contextlib import closing
            from win_window import GameWindow
            from pilot import wait_menu, run, CHALLENGE_ENTRIES
            from board_model import warmup_board_model
            from solver import warmup_native_search
            from opening_book import get_book
            if not warmup_board_model() or not warmup_native_search() or get_book() is None:
                raise RuntimeError('Raft model, native search or opening book unavailable')
            with closing(GameWindow(stopped.is_set)) as game:
                scenes = {'hub', 'stage_start', 'board', 'team_auto', 'team_start', 'tutorial'} | CHALLENGE_ENTRIES
                scene = wait_menu(game, scenes, seconds=10, stable_for=.3)
                publish('ready', hwnd=game.hwnd, phase=scene)
                token = wait_for_start(args.status.parent / 'start.json', args.job_id, stopped.is_set)
                if token['metadata']['hwnd'] != game.hwnd:
                    raise RuntimeError('Raft window changed')
                if config.resource_budget is not None and not config.entry_only:
                    if config.rounds != 1 or scene not in {'hub', 'challenge_continue'}:
                        raise RuntimeError('Raft budget requires one verified entry')
                    wait_menu(game, {scene}, seconds=2, stable_for=.2)
                if config.entry_only:
                    summary = scene
                    if scene == 'board':
                        from diagnostics import capture_and_inspect_live
                        move = capture_and_inspect_live(stopped.is_set)['recommendation']
                        if not move:
                            raise RuntimeError('No confirmed board recommendation')
                        summary = str(move['move'])
                    publish('complete', completed=0, summary=summary)
                else:
                    def notify(phase, *values):
                        publish('running', phase=phase, details=list(map(str, values)))
                    run(game, config.rounds, notify, auto_refill=False)
                    game.check_stop()
                    publish('complete', completed=config.rounds)
        elif config.task == 'fishing':
            from auto_fishing import enable_dpi_awareness, run
            enable_dpi_awareness()
            count = {'catches': 0}
            def progress(value):
                count.update(value)
                publish('running', progress=value)
            target = config.target
            if target is None: raise ValueError('Fishing requires a finite catch target')
            options = argparse.Namespace(window_title='hololive-Dreams', language='zh-TW',
                fps=40., lead=.20, deadband=.018, pulse_hz=7., once=False,
                target_streak=0, target_catches=target, stop_hotkey=stop_key,
                max_seconds=600., debug_dir=str(args.status.parent / 'diagnostics'), record=False)
            def status(text):
                print(json.dumps({'utc': datetime.now(timezone.utc).isoformat(),
                                  'event': 'upstream_status', 'message': text}, ensure_ascii=False), flush=True)
            run(options, stop_event=stopped, status_callback=status,
                progress_callback=progress)
            if stopped.is_set():
                publish('cancelled', completed=count['catches'])
                return 2
            if count['catches'] < target: raise RuntimeError('Catch target was not reached')
            publish('complete', completed=count['catches'])
        elif config.task == 'jump_rope':
            if config.rounds != 1:
                raise ValueError('Jump worker requires one separately authorized round')
            from batch_session import BatchSession, SessionConfig
            from jump_rope_bot import JumpRopeBot
            from detector import FullFrameDetector
            from focus_recovery import FocusRecovery
            def cancelled():
                return stopped.is_set() or args.stop.exists() or not parent_alive(args.parent_pid)
            detector = FullFrameDetector(backend='auto', stopped=cancelled)
            authorization = {'ready': False, 'error': None}
            def capture_event(event):
                if event.get('event') != 'first_frame' or authorization['ready']:
                    return
                authorization['ready'] = True
                publish('ready', phase='capture_ready', backend=detector.backend)
                try:
                    wait_for_start(args.status.parent / 'start.json', args.job_id, cancelled, timeout=None)
                    publish('running', phase='authorized')
                except Exception as error:
                    # FocusRecovery records and swallows sink exceptions. Set
                    # the actual stop state before returning from that callback.
                    authorization['error'] = error
                    stopped.set()
                    session.stop()
            from daily.window_capture import game_in_foreground, game_pid

            class ParentFocus(FocusRecovery):
                def ensure(self, hwnd, *, stopped, release=lambda: None):
                    if game_in_foreground(hwnd):
                        return not stopped()
                    release()
                    pid = game_pid(hwnd)
                    pending = args.status.parent / 'focus_pending'
                    pending.touch()
                    while not stopped() and not cancelled():
                        if game_pid(hwnd) != pid:
                            return False
                        if not pending.exists() and game_in_foreground(hwnd):
                            return True
                        time.sleep(.05)
                    return False

            focus = ParentFocus(diagnostics=True, sink=capture_event)
            def make_bot(options, **kwargs):
                upstream_stop = kwargs.pop('stop_requested')
                return JumpRopeBot(replace(options, auto_start=False), detector=detector,
                    focus_recovery=focus, diagnostic_session=session.diagnostics,
                    diagnostic_round=1, stop_requested=lambda: cancelled() or upstream_stop(), **kwargs)
            def report_jump(kind, value):
                if kind == 'round_done':
                    number, reason, taps = value
                    value = {'round': number, 'stop_reason': reason, 'tap_count': taps}
                print(json.dumps({'event': kind, 'value': value}, default=str), flush=True)
            session = BatchSession(SessionConfig(rounds=config.rounds, stop_hotkey=stop_key,
                diagnostics=True, score_limit=config.score_limit),
                bot_factory=make_bot, base=args.status.parent / 'diagnostics', notify=report_jump)
            session.focus_recovery = focus
            stop_hooks.append(session.stop)
            if stopped.is_set(): session.stop()
            session.run()
            if authorization['error'] is not None:
                raise RuntimeError(str(authorization['error'])) from authorization['error']
            if not authorization['ready']:
                raise RuntimeError('Jump capture never reached readiness')
            if session.stop_reason == 'stopped':
                publish('cancelled', completed=session.completed_rounds)
                return 2
            if session.completed_rounds != config.rounds:
                raise RuntimeError('Round target was not reached')
            archive = session.diagnostics.archive if session.diagnostics else None
            publish('complete', completed=session.completed_rounds,
                    diagnostic_directory=str(args.status.parent / 'diagnostics'),
                    diagnostic_archive=str(archive) if archive else None)
        elif config.task == 'cooking':
            if config.rounds != 1:
                raise ValueError('Cooking worker requires one separately authorized round')
            os.environ['COOKING_STOP_FILE'] = str(args.stop)
            os.environ['COOKING_STOP_KEY'] = stop_key
            os.environ['COOKING_TOGGLE_FILE'] = str(args.status.parent / 'toggle')
            stop_hooks.append(lambda: args.stop.touch(exist_ok=True))
            from daily.cooking_runtime import load_cooking
            model, assets, warmup = load_cooking(source)
            from standalone import Desktop, play
            import diagnostic_store as diagnostics
            directory = args.status.parent / 'diagnostics'
            store = diagnostics.configure(directory, True, module='cooking',
                                          models=assets, warmup_ms=warmup)
            try:
                desktop = Desktop('hololive-Dreams')
                try:
                    if desktop.capture_packet(timeout=2) is None:
                        raise RuntimeError('Cooking capture is not ready in the foreground')
                    publish('ready', phase='capture_ready', backend=model.runtime.backend)
                    wait_for_start(args.status.parent / 'start.json', args.job_id,
                        lambda: stopped.is_set() or args.stop.exists() or not parent_alive(args.parent_pid), timeout=None)
                    publish('running', phase='authorized')
                    deadline = time.monotonic()+60
                    while True:
                        if stopped.is_set() or args.stop.exists() or not parent_alive(args.parent_pid):
                            raise InterruptedError('Cooking start cancelled')
                        packet = desktop.capture_packet(timeout=2, stop_requested=stopped.is_set)
                        frame = None if packet is None else packet.image
                        if frame is None:
                            raise RuntimeError('Cooking lost foreground before the order screen')
                        canonical, _, _ = model.normalize(frame)
                        phase = model.screen_state.classify(canonical)['phase']
                        if phase in {'order', 'playing'}:
                            break
                        if time.monotonic() >= deadline:
                            raise RuntimeError('Cooking order screen did not appear after authorized start')
                        time.sleep(.1)
                finally:
                    desktop.close()
                if stopped.is_set() or args.stop.exists():
                    raise InterruptedError('Cooking start cancelled')
                options = argparse.Namespace(title='hololive-Dreams', output=directory,
                    fps=20, burst_after_dish=False, seconds=420, diagnostic_lossless_interval=2.)
                result = play(options, model, autostart=True,
                              status_callback=lambda phase: publish('running', phase=phase))
                if stopped.is_set() or args.stop.exists():
                    publish('cancelled', completed=0)
                    return 2
                reading = result.get('result', {})
                if not result.get('natural_end') or reading.get('verified') is not True:
                    raise RuntimeError('Cooking did not confirm natural completion and result numbers')
            finally:
                archive = store.finish()
            publish('complete', completed=1, result=reading,
                    diagnostic_directory=str(directory), diagnostic_archive=str(archive) if archive else None)
        else:
            import ctypes
            from ctypes import wintypes
            import auto_bot as bot
            from daily.game_process import GameProcess
            from daily.high_low_worker import play, wait_for_table
            stop_hooks.append(lambda: setattr(bot, 'bot_running', False))

            def cancelled():
                return stopped.is_set() or args.stop.exists() or not parent_alive(args.parent_pid)

            window = bot.find_game_window()
            if not window or ctypes.windll.user32.IsIconic(window):
                raise RuntimeError('High & Low game window is unavailable')
            hwnd = window
            game = GameProcess(hwnd)
            try:
                foreground = ctypes.windll.user32.GetForegroundWindow
                foreground.restype = wintypes.HWND

                def verify_window():
                    if (game.backend.pid_for_window(hwnd) != game.pid
                            or not game.backend.is_running(game.handle) or foreground() != hwnd):
                        raise RuntimeError('High & Low lost its original foreground game window')

                find_window = bot.find_game_window

                def find_verified_window():
                    if cancelled():
                        raise InterruptedError('High & Low cancelled')
                    verify_window()
                    current = find_window()
                    if current != hwnd or ctypes.windll.user32.IsIconic(hwnd):
                        raise RuntimeError('High & Low capture window changed')
                    return current

                bot.find_game_window = find_verified_window
                publish('ready', phase='window_ready', hwnd=hwnd)
                decision = wait_for_start(args.status.parent / 'start.json', args.job_id, cancelled)
                if decision.get('metadata', {}).get('hwnd') != hwnd:
                    raise RuntimeError('High & Low recording window does not match worker window')
                publish('running', phase='authorized')
                bot.bot_running = True
                wait_for_table(bot, cancelled)
                bot.DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
                result = play(bot, config.strategy, cancelled=cancelled, publish=publish,
                              verify_window=verify_window)
                publish('complete', completed=1, result=result)
            finally:
                bot.bot_running = False
                bot.close_game_capture()
                game.close()
        return 0
    except Exception as error:
        if hotkey_stop.is_set():
            publish('cancelled')
            return 2
        publish('failed', error=f'{type(error).__name__}: {error}')
        raise
    finally:
        finished.set()


if __name__ == '__main__':
    raise SystemExit(main())

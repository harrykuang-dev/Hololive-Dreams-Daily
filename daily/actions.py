"""Maa custom actions with explicit result and entry-only evidence."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import threading
import time
import uuid

from maa.custom_action import CustomAction

from .contracts import ConfigurationError, TaskConfig, TaskResult, TaskStatus
from .inputs import Cancelled
from .journal import Journal
from .navigation import EntryUnavailable, NavigationError, Navigator, SessionDisplaced, wait_for_frame
from .settings import read_settings
from .resources import ResourceUnavailable
from .live import SoloLiveRunner
from .auto_supervisor import AutoSupervisor
from .watchdog_launcher import session_directory
from .multiplayer import MultiplayerLiveRunner
from .holowork import HoloWorkRunner
from .recording import GameAudit, GameRecording, recording_directory, video_enabled
from .calendar import DailyAttempts, DailyUnavailable, TEST_DELAY, game_day, holowork_slot, work_round_key
from .park import GIFT_PLACES, ParkRunner
from .fishing import FishingRunner
from .high_low import HighLowRunner
from .jump import JumpRunner
from .cooking import CookingRunner
from .rewards import RewardsRunner
from .window_capture import game_in_foreground, request_game_foreground
from .window_placement import WindowPlacement, restore_game_window

def refresh_input_scale(controller):
    if not controller.post_screencap().wait().succeeded:
        raise NavigationError('遊戲視窗調整後未能更新操作座標')


ROOT = Path(__file__).resolve().parents[1]
DAILY_STEPS = (
    ('holowork', 'holoWork', ('holowork',)),
    ('park_gifts', '樂園禮物與抽獎', tuple(place.key for place in GIFT_PLACES) + ('lottery',)),
    ('high_low', '比大小', ('high_low',)),
    ('cooking', '料理', ()),
    ('solo_live', '單人 Auto Live', ()),
    ('rewards', '任務獎勵與禮物箱', ()),
)

FOREGROUND_WAIT = 15


def wait_for_daily_window(ledger, stopping):
    waiting = False
    max_wait = TEST_DELAY.total_seconds()
    deadline = time.monotonic() + max_wait
    while True:
        if stopping():
            raise Cancelled('已停止')
        now = ledger.clock()
        opens = ledger.wait_until(now)
        if opens is None:
            return
        remaining = (opens - now).total_seconds()
        if remaining > max_wait or time.monotonic() >= deadline:
            raise DailyUnavailable(ledger.wait_message(opens))
        if not waiting:
            print(f'{ledger.wait_message(opens)}；到時再開始操作遊戲。', flush=True)
            waiting = True
        time.sleep(min(.25, remaining))


def wait_for_game_foreground(hwnd, stopping):
    if stopping():
        raise Cancelled('已停止')
    if game_in_foreground(hwnd):
        return
    print(f'等待空閒後恢復遊戲前景（最多 {FOREGROUND_WAIT} 秒）', flush=True)
    request_game_foreground(hwnd)
    deadline = time.monotonic() + FOREGROUND_WAIT
    retry = deadline - FOREGROUND_WAIT + 3
    while True:
        if stopping():
            raise Cancelled('已停止')
        if game_in_foreground(hwnd):
            return
        now = time.monotonic()
        if now >= deadline:
            raise NavigationError('等待遊戲前景逾時，未開始任何日常操作')
        if now >= retry:
            request_game_foreground(hwnd)
            retry = now + 3
        time.sleep(.1)


class RunDailyTask(CustomAction):
    def __init__(self, *, record=None):
        super().__init__()
        self.record = record
        self.session = None
        self._lock = threading.Lock()

    def run(self, context, argv):
        if not self._lock.acquire(blocking=False):
            print('另一項日常仍持有遊戲控制權', flush=True)
            return False
        self.session = datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8]
        navigator = recording = journal = config = result = None
        recording_start_attempted = False

        def report(value):
            nonlocal result
            result = value
            if recording:
                recording.mark('task_result', **value.to_dict())
            journal.record(config, value, session=self.session,
                           recording=recording.paths() if recording else None)

        def stopped(status, reason):
            return TaskResult(status, reason,
                              result.completed_rounds if result else 0,
                              result.evidence if result else None,
                              pending_round=result.pending_round if result else False)

        try:
            raw = read_settings(context, argv.node_name.removeprefix('Daily_'))
            config = TaskConfig.parse(raw)
            data = Path(os.environ.get('PI_USER_DATA_DIR', ROOT / 'userdata')) / 'daily'
            journal = Journal(data / 'results')
            label = f'{self.session}-{config.task}'
            enabled = video_enabled(context) if self.record is None else self.record
            if enabled:
                recording = GameRecording(context.tasker.controller, recording_directory(ROOT, data), label)
            else:
                recording = GameAudit(context.tasker.controller, data / 'audit', label)
            ledger = DailyAttempts.from_runtime(ROOT, data, recording)
            stopping = lambda: context.tasker.stopping
            if (config.task == 'daily_routine'
                    or not config.entry_only and config.task in {'holowork', 'park_gifts', 'high_low'}):
                wait_for_daily_window(ledger, stopping)
            placement = WindowPlacement.load(ROOT)
            if placement is not None:
                resized = restore_game_window(recording.hwnd, placement, stopping)
            wait_for_game_foreground(recording.hwnd, stopping)
            recording_start_attempted = True
            recording.start()
            if placement is not None:
                recording.mark('game_window_verified', **vars(placement), resized=resized)
                if resized:
                    refresh_input_scale(context.tasker.controller)
            navigator = Navigator(context, ROOT / 'resource', data / 'evidence' / self.session,
                                  recording=recording)
            if hasattr(navigator, 'bind_focus'):
                navigator.bind_focus(placement)
            from .capture import NavigationFrames
            navigator.frames = NavigationFrames(recording.hwnd)
            navigator.daily_attempts = ledger
            report(TaskResult(TaskStatus.RUNNING, '執行中'))
            params = getattr(argv, 'custom_action_param', None)
            steps = json.loads(params or '{}').get('resume_steps') if config.task == 'daily_routine' else None
            if steps is None:
                report(self.execute(navigator, config, progress=report))
            else:
                report(self.run_routine(navigator, config, report, resume_steps=steps))
        except (ResourceUnavailable, DailyUnavailable, EntryUnavailable) as error:
            result = stopped(TaskStatus.SKIPPED, str(error))
        except Cancelled:
            result = stopped(TaskStatus.CANCELLED, '已停止')
        except SessionDisplaced as error:
            result = TaskResult(TaskStatus.FAILED, str(error), result.completed_rounds if result else 0,
                                error.evidence, pending_round=result.pending_round if result else False)
        except Exception as error:
            print(f'執行錯誤：{type(error).__name__}: {error}', flush=True)
            result = stopped(TaskStatus.FAILED, str(error))
        finally:
            try:
                try:
                    if navigator is not None:
                        try:
                            navigator.inputs.release_all()
                        finally:
                            if getattr(navigator, 'frames', None) is not None:
                                navigator.frames.close()
                except Exception as error:
                    result = stopped(TaskStatus.FAILED, f'釋放輸入失敗：{error}')
                try:
                    if recording_start_attempted:
                        try:
                            recording.mark('task_end', **result.to_dict())
                        finally:
                            recording.stop()
                except Exception as error:
                    result = stopped(TaskStatus.FAILED, f'{result.reason}；執行紀錄未完整保存：{error}')
                if journal is not None and config is not None:
                    journal.record(config, result, session=self.session,
                                   recording=recording.paths() if recording else None)
            finally:
                self._lock.release()
        print(json.dumps(result.to_dict(), ensure_ascii=False), flush=True)
        if result.status == TaskStatus.SKIPPED and config is not None and config.task in {'cooking', 'jump_rope', 'puka_puka'}:
            # A requested game that never started must not look like a passed
            # gameplay task in the GUI. The journal retains the precise skip.
            return False
        # An entry check is successful navigation, not completed gameplay.
        return result.status in (TaskStatus.COMPLETE, TaskStatus.ENTRY_VERIFIED,
                                 TaskStatus.NAVIGATION_VERIFIED, TaskStatus.SKIPPED)

    def execute(self, navigator: Navigator, config: TaskConfig, *, progress=lambda result: None) -> TaskResult:
        if config.task == 'daily_routine':
            return self.run_routine(navigator, config, progress)
        if config.task == 'multi_live' and not config.entry_only:
            sessions = session_directory(ROOT)
            recording = navigator.recording

            def supervisor():
                return AutoSupervisor(ROOT, Path(sys.executable), sessions, recording.hwnd,
                                      guard=navigator.inputs.check, stopping=navigator.inputs.stopping,
                                      trace=recording.mark)

            return MultiplayerLiveRunner(navigator, supervisor, progress).run(config)
        if config.task == 'high_low' and not config.entry_only:
            data = Path(os.environ.get('PI_USER_DATA_DIR', ROOT / 'userdata')) / 'daily'
            return HighLowRunner(navigator, ROOT, data, progress).run(config)
        if config.task == 'park_gifts':
            return self.run_park(navigator, config, progress)
        if config.task == 'connect':
            if getattr(self, 'live_leader', None):
                from .rotation import verify_leader
                observation = verify_leader(navigator, self.live_leader)
            elif getattr(self, 'park_role', None):
                if self.park_role.startswith(':check:'):
                    from .rotation import check_park_ui
                    observation = check_park_ui(navigator, self.park_role[7:])
                else:
                    observation = navigator.change_park_role(self.park_role)
            elif getattr(self, 'require_home', False):
                observation = navigator.wait_for({'home'}, timeout=150, startup=True)
            else:
                try:
                    observation, _ = wait_for_frame(navigator, lambda frame: frame.scene)
                except SessionDisplaced:
                    observation = navigator.wait_for({'home'}, timeout=150, startup=True)
            evidence = navigator.save(observation, 'connected')
            return TaskResult(TaskStatus.COMPLETE, f'已確認畫面：{observation.scene}', evidence=evidence)
        if config.task == 'puka_puka':
            from .raft import run_raft
            data = Path(os.environ.get('PI_USER_DATA_DIR', ROOT / 'userdata')) / 'daily'
            return run_raft(navigator, ROOT, data, config, progress)
        routes = {'fishing': navigator.to_fishing_second,
                  'high_low': navigator.to_high_low_entry,
                  'holowork': navigator.to_holowork,
                  'solo_live': navigator.to_solo_setup,
                  'multi_live': navigator.to_multi_portal,
                  'cooking': lambda: navigator.to_minigame_setup('cooking'),
                  'jump_rope': lambda: navigator.to_minigame_setup('jump_rope'),
                  'rewards': navigator.to_daily_missions}
        if config.task == 'holowork' and getattr(self, 'work_round', None) is not None:
            ledger = navigator.daily_attempts
            key = work_round_key(self.work_round, ledger.clock())
            if key in ledger.attempted_tasks():
                raise DailyUnavailable('本輪 holoWork 已有操作紀錄，未重複收取或派遣')
        observation = routes[config.task]()
        evidence = navigator.save(observation, config.task + '-entry')
        if config.entry_only:
            actual_entry = config.task in ('fishing', 'rewards', 'cooking', 'jump_rope', 'solo_live', 'holowork', 'high_low')
            return TaskResult(TaskStatus.ENTRY_VERIFIED if actual_entry else TaskStatus.NAVIGATION_VERIFIED,
                              '互動入口已驗證，未執行消耗操作' if actual_entry else
                              '已驗證選單導航，尚未驗證遊戲開始入口', evidence=evidence)
        if config.task == 'solo_live':
            return SoloLiveRunner(navigator, progress).run(config)
        if config.task == 'holowork':
            return self.run_holowork(navigator, progress)
        if config.task == 'rewards':
            return RewardsRunner(navigator, progress).run()
        if config.task == 'fishing':
            data = Path(os.environ.get('PI_USER_DATA_DIR', ROOT / 'userdata')) / 'daily'
            return FishingRunner(navigator, ROOT, data, progress).run(config)
        if config.task == 'jump_rope':
            data = Path(os.environ.get('PI_USER_DATA_DIR', ROOT / 'userdata')) / 'daily'
            return JumpRunner(navigator, ROOT, data, progress).run(config)
        if config.task == 'cooking':
            data = Path(os.environ.get('PI_USER_DATA_DIR', ROOT / 'userdata')) / 'daily'
            return CookingRunner(navigator, ROOT, data, progress).run(config)
        raise ConfigurationError('未知任務')

    def run_holowork(self, navigator, progress):
        ledger = navigator.daily_attempts
        attempt = None

        def reserve():
            nonlocal attempt
            if attempt is None:
                target = getattr(self, 'work_round', None)
                key = work_round_key(target, ledger.clock()) if target else holowork_slot(ledger.clock())
                attempt = ledger.reserve(key)

        try:
            result = HoloWorkRunner(navigator, progress).run(before_change=reserve)
        except Exception as error:
            if attempt is not None:
                attempt.finish(error=error)
            raise
        if attempt is not None:
            attempt.finish(evidence=result.evidence)
        return result

    def run_park(self, navigator, config, progress):
        ledger = navigator.daily_attempts
        day = game_day(ledger.clock())
        count, evidence = 0, None
        outcomes = []
        missing = []
        placement = WindowPlacement.load(ROOT)

        def update(value):
            progress(replace(value, completed_rounds=count + value.completed_rounds,
                             evidence=value.evidence or evidence))

        for task, label, keys in (('park_gifts', '角色禮物', {p.key for p in GIFT_PLACES}),
                                  ('lottery', '刮刮樂', {'lottery'})):
            navigator.inputs.check()
            if game_day(ledger.clock()) != day:
                raise Cancelled('遊戲已換日，已停止樂園任務')
            if not config.entry_only and keys.issubset(ledger.completed_tasks()):
                outcomes.append(label + '今日已完成')
                continue
            if placement is not None:
                recording = navigator.recording
                resized = restore_game_window(recording.hwnd, placement, navigator.inputs.stopping)
                recording.mark('game_window_verified', step=task, **vars(placement), resized=resized)
                if resized:
                    refresh_input_scale(navigator.controller)
            try:
                result = ParkRunner(navigator, update).run(replace(config, task=task))
            except EntryUnavailable:
                missing.append(label)
                continue
            evidence = result.evidence or evidence
            count += result.completed_rounds
            if result.pending_round or result.status not in (TaskStatus.COMPLETE, TaskStatus.ENTRY_VERIFIED):
                return replace(result, completed_rounds=count, evidence=evidence)
            if not config.entry_only and not keys.issubset(ledger.completed_tasks()):
                missing.append(label)
            else:
                outcomes.append(label + '已確認')
            progress(TaskResult(TaskStatus.RUNNING, label + '：' + result.reason, count, evidence))
        if missing:
            return TaskResult(TaskStatus.FAILED, '、'.join(missing) + '尚未完整確認', count, evidence)
        status = TaskStatus.ENTRY_VERIFIED if config.entry_only else TaskStatus.COMPLETE
        return TaskResult(status, '｜'.join(outcomes), count, evidence)

    def run_routine(self, navigator, config, progress, *, resume_steps=None):
        steps = DAILY_STEPS
        if resume_steps is not None:
            if (not isinstance(resume_steps, list) or not resume_steps
                    or any(not isinstance(step, str) for step in resume_steps)
                    or len(set(resume_steps)) != len(resume_steps)
                    or set(resume_steps) - {task for task, _, _ in DAILY_STEPS}):
                raise ConfigurationError('續跑項目設定無效')
            steps = tuple(step for step in DAILY_STEPS if step[0] in resume_steps)
        ledger = navigator.daily_attempts
        day = game_day(ledger.clock())
        guard = ledger.guard

        def same_day():
            guard()
            if game_day(ledger.clock()) != day:
                raise Cancelled('遊戲已換日，已停止本輪日常')

        # Keep all daily reservations in the game day this run started in.
        ledger.guard = same_day
        try:
            return self.run_routine_steps(navigator, config, progress, same_day, steps)
        finally:
            ledger.guard = guard

    def run_routine_steps(self, navigator, config, progress, same_day, steps=DAILY_STEPS):
        ledger = navigator.daily_attempts
        data = Path(os.environ.get('PI_USER_DATA_DIR', ROOT / 'userdata')) / 'daily'
        outcomes, completed, evidence = [], 0, None
        pending = False
        placement = WindowPlacement.load(ROOT)
        for task, label, keys in steps:
            same_day()
            navigator.inputs.check()
            verified = set(ledger.completed_tasks()) if keys else set()
            work_done = task == 'holowork' and any(
                key.startswith('holowork_round_') and key.removeprefix('holowork_round_').isdigit()
                for key in verified)
            if work_done or (keys and verified.issuperset(keys)):
                completed += 1
                outcomes.append(f'{label}：今日已完成')
                continue
            if placement is not None:
                recording = navigator.recording
                resized = restore_game_window(recording.hwnd, placement, navigator.inputs.stopping)
                recording.mark('game_window_verified', step=task, **vars(placement), resized=resized)
                if resized:
                    refresh_input_scale(navigator.controller)
            options = TaskConfig(task, strategy=config.strategy)

            def update(value):
                nonlocal pending, evidence
                pending = value.pending_round
                evidence = value.evidence or evidence
                progress(TaskResult(TaskStatus.RUNNING, f'{label}：{value.reason}', completed,
                                    evidence, pending_round=pending))

            try:
                if task == 'cooking':
                    result = CookingRunner(navigator, ROOT, data, update).run(
                        TaskConfig(task, rounds=3, resource_budget=90), required_cost=30, daily_ledger=ledger)
                elif task == 'solo_live':
                    result = SoloLiveRunner(navigator, update).run(
                        TaskConfig(task, rounds=10, resource_budget=10), drain=True)
                elif task == 'rewards':
                    navigator.to_daily_missions()
                    result = RewardsRunner(navigator, update).run(missions_and_gifts_only=True)
                else:
                    if task == 'high_low' and task not in ledger.attempted_tasks():
                        current = navigator.observe()
                        # Preserve recovery from a table or open dialogue.
                        if current.scene == 'home':
                            navigator.open_notifications()
                    result = self.execute(navigator, options, progress=update)
            except (ResourceUnavailable, DailyUnavailable, EntryUnavailable) as error:
                result = TaskResult(TaskStatus.SKIPPED, str(error), pending_round=pending)
            except NavigationError as error:
                result = TaskResult(TaskStatus.FAILED, str(error), pending_round=pending)
            if result.status == TaskStatus.CANCELLED:
                raise Cancelled(result.reason)
            evidence = result.evidence or evidence
            pending = result.pending_round
            verified = set(ledger.completed_tasks()) if keys else set()
            # holoWork already running can be verified without claiming or dispatching.
            done = (result.status == TaskStatus.COMPLETE and not pending
                    and (task == 'holowork' or not keys or verified.issuperset(keys)))
            if done:
                completed += 1
            reason = result.reason
            if not done and result.status == TaskStatus.COMPLETE:
                reason += '，仍有每日項目未確認'
            outcomes.append(f'{label}：{reason}')
            if navigator.recording:
                navigator.recording.mark('routine_step', task=task, verified=done, **result.to_dict())
            progress(TaskResult(TaskStatus.RUNNING, '｜'.join(outcomes), completed, evidence,
                                pending_round=pending))
            if pending:
                break
        if not pending:
            same_day()
            try:
                navigator.to_home()
            except (EntryUnavailable, NavigationError) as error:
                outcomes.append(f'返回樂園：{error}')
                return TaskResult(TaskStatus.FAILED, '｜'.join(outcomes), completed, evidence)
        status = TaskStatus.COMPLETE if completed == len(steps) else TaskStatus.FAILED
        return TaskResult(status, '｜'.join(outcomes), completed, evidence, pending_round=pending)

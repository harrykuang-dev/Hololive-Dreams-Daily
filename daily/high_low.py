"""Recorded entry, isolated gameplay and verified exit for High & Low."""
import json
from pathlib import Path
import time

from .calendar import DailyUnavailable
from .high_low_worker import NO_CREDIT_TIMEOUT
from .contracts import ConfigurationError, TaskResult, TaskStatus
from .navigation import NavigationError
from .workers import WorkerSupervisor


class HighLowRunner:
    def __init__(self, navigator, root, data, progress=lambda result: None):
        self.nav, self.root, self.data, self.progress = navigator, root, data, progress

    def table(self, observation):
        return self.nav.high_low_idle_table(observation) is not None

    def dialogue_button(self, observation):
        if observation.scene not in ('park_dialogue', None):
            return None
        footer = self.nav.vision.match(observation.image, 'park_dialogue_next')
        if footer is None and not self.nav.park_dialogue_footer(observation):
            return None
        icons = self.nav.vision.find_all(observation.image, 'high_low_host_icon', roi=(270, 65, 740, 370))
        if len(icons) != 1:
            return None
        return (1038, 690)

    def open_table(self):
        deadline = time.monotonic() + 23
        interacted = False
        previous = None
        clicks = 0
        next_click = 0.
        while True:
            frame = self.nav.observe()
            if self.table(frame):
                return
            now = time.monotonic()
            if now >= deadline:
                self.nav.save(frame, 'high-low-entry-unconfirmed')
                raise NavigationError('未能確認比大小牌桌，未投注')
            button = self.dialogue_button(frame)
            if button is not None:
                interacted = True
                if previous == button and clicks < 4 and now >= next_click:
                    self.nav.inputs.click(*button)
                    clicks += 1
                    next_click = time.monotonic() + 2.5
                    button = None
            elif (not interacted and frame.scene == 'home'
                  and len(self.nav.text(frame, '^比大小$', (700, 300, 560, 310))) == 1):
                self.nav.inputs.key(0x45, .12)
                interacted = True
                next_click = time.monotonic() + .5
            previous = button
            self.nav.inputs.pause(.12)

    def finished_button(self, observation):
        if not self.nav.vision.match(observation.image, 'high_low_close'):
            return None
        message = r'^已達最高獲得金額[，, ]*遊戲結束$'
        if len(self.nav.text(observation, message, (465, 610, 460, 65))) != 1:
            return None
        ends = self.nav.text(observation, '^結束$', (930, 610, 300, 75))
        return ends[0].box if len(ends) == 1 else None

    def verify_limit(self, reason):
        deadline = time.monotonic() + 8
        while True:
            final = self.nav.observe()
            if self.finished_button(final):
                return final, 'cap'
            if reason != 'cap':
                return final, reason
            if time.monotonic() >= deadline:
                self.nav.save(final, 'high-low-limit-unconfirmed')
                raise NavigationError('比大小帳目達標但未確認遊戲上限，已保留現場，停止投注')
            self.nav.inputs.pause(.2)

    def leave_table(self):
        deadline = time.monotonic()+30
        finished_closed = table_closed = False
        last_button = None
        clicks = 0
        next_click = 0.
        while True:
            observation = self.nav.observe()
            if time.monotonic() >= deadline:
                self.nav.save(observation, 'high-low-exit-unconfirmed')
                raise NavigationError('比大小已停止，未確認安全的離開牌桌按鈕')
            if observation.scene == 'home':
                return self.nav.wait_for({'home'}, timeout=5)
            button = self.dialogue_button(observation)
            if button and last_button == button and time.monotonic() >= next_click and clicks < 3:
                self.nav.inputs.click(*button)
                clicks += 1
                next_click = time.monotonic() + 2.5
                button = None
            elif not table_closed and (close := self.nav.high_low_idle_table(observation)):
                x, y, w, h = close.box
                self.nav.inputs.click(x+w//2, y+h//2)
                table_closed = True
            elif not finished_closed and (end := self.finished_button(observation)):
                x, y, w, h = end
                self.nav.inputs.click(x+w//2, y+h//2)
                finished_closed = True
            last_button = button
            self.nav.inputs.pause(.12)

    def run(self, config):
        if 'high_low' in self.nav.daily_attempts.attempted_tasks():
            current = self.nav.observe()
            if self.finished_button(current) or self.dialogue_button(current):
                returned = self.leave_table()
                evidence = self.nav.save(returned, 'high-low-returned-home')
                return TaskResult(TaskStatus.COMPLETE, '已關閉原有比大小結算並返回樂園', evidence=evidence)
            raise DailyUnavailable('比大小本遊戲日已有嘗試紀錄')
        path = self.root / 'config/modules.json'
        settings = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        python = Path(settings.get('python', self.root / 'runtime/modules/python.exe'))
        modules = Path(settings.get('module_root', self.root / 'upstream/holodori/components'))
        if (not python.is_file() or not (modules / 'high_low/auto_bot.py').is_file()
                or not (modules / 'high_low/flip_tracker.py').is_file()):
            raise ConfigurationError('比大小獨立模組執行環境尚未準備')
        current = self.nav.observe()
        if (not self.table(current) and self.dialogue_button(current) is None
                and not (current.scene == 'home' and len(self.nav.text(current, '^比大小$', (700, 300, 560, 310))) == 1)):
            self.nav.to_high_low_entry()
        attempt = None
        hwnd = self.nav.recording.hwnd

        def ready(status):
            nonlocal attempt
            if status.get('phase') != 'window_ready' or status.get('hwnd') != hwnd:
                raise NavigationError('比大小工作程序與錄影視窗不符')
            self.open_table()
            if getattr(self.nav, 'frames', None) is not None:
                self.nav.frames.close()
            attempt = self.nav.daily_attempts.reserve('high_low')
            self.progress(TaskResult(TaskStatus.RUNNING, '比大小牌桌已確認，準備投注', pending_round=True))
            return {'hwnd': hwnd}

        def progress(record):
            self.nav.recording.mark('module_status', **record)
            if record.get('phase') == 'settled':
                self.progress(TaskResult(TaskStatus.RUNNING, f"已確認入帳 {record['credited']} 枚硬幣",
                                         record['wins'], pending_round=True))
            elif record.get('phase') == 'round_failed':
                self.progress(TaskResult(TaskStatus.RUNNING, f"比大小仍在進行，已入帳 {record['credited']} 枚硬幣",
                                         record['wins'], pending_round=True))

        worker = WorkerSupervisor(self.root, python, self.data / 'workers', module_root=modules,
            stopping=lambda: self.nav.context.tasker.stopping, guard=self.nav.inputs.check,
            progress=progress, emergency_release=lambda: self.nav.inputs.wait(self.nav.controller.post_touch_up(0)))
        try:
            outcome = worker.run(config, timeout=NO_CREDIT_TIMEOUT, stop_grace=2, on_ready=ready)
            result = outcome.evidence.get('result', {})
            credited, wins = result.get('credited'), result.get('wins')
            reason = result.get('reason')
            if (attempt is None or type(credited) is not int or credited < 0 or type(wins) is not int or wins < 0
                    or reason not in {'cap', 'phases', 'single', 'time_budget'}
                    or (reason == 'time_budget' and config.strategy == 'single')
                    or (reason == 'phases' and config.strategy != 'aggressive')
                    or (reason == 'single' and (config.strategy != 'single' or wins > 1))):
                raise NavigationError('比大小未回報有效的結算或上限證據')
            final, reason = self.verify_limit(reason)
            evidence = self.nav.save(final, 'high-low-stopped')
            if reason == 'cap':
                attempt.finish(evidence=evidence)
            if reason == 'single':
                message = f'比大小已完成一局，入帳 {credited} 枚硬幣'
            else:
                message = f'比大小已確認 {wins} 次入帳，共 {credited} 枚硬幣'
                if reason == 'time_budget':
                    message += '，連續 27 分鐘未入帳，已停止新投注'
            message += '，已達今日上限' if reason == 'cap' else '，尚未確認今日上限'
            completed = 1 if reason == 'single' else wins
            self.progress(TaskResult(TaskStatus.RUNNING, message, completed, evidence))
            self.leave_table()
            if reason != 'cap':
                attempt.finish_session(evidence=evidence, reason=reason)
            status = TaskStatus.SKIPPED if reason == 'time_budget' else TaskStatus.COMPLETE
            return TaskResult(status, message, completed, evidence)
        except Exception as error:
            if attempt is not None and attempt.record['state'] == 'pending':
                attempt.finish(error=error)
            raise

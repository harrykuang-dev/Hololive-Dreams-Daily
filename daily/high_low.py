"""Recorded entry, isolated gameplay and verified exit for High & Low."""
import json
from pathlib import Path
import time

from .calendar import DailyUnavailable
from .contracts import ConfigurationError, TaskResult, TaskStatus
from .navigation import NavigationError, wait_for_frame
from .workers import WorkerSupervisor


class HighLowRunner:
    def __init__(self, navigator, root, data, progress=lambda result: None):
        self.nav, self.root, self.data, self.progress = navigator, root, data, progress

    def table(self, observation):
        return self.nav.high_low_idle_table(observation) is not None

    def dialogue_button(self, observation):
        if observation.scene != 'park_dialogue':
            return None
        footer = self.nav.vision.match(observation.image, 'park_dialogue_next')
        # All park dialogue can share the footer. The playing-card icon
        # above the host distinguishes High & Low, even on a resumed run.
        if footer is None or len(self.nav.vision.find_all(
                observation.image, 'high_low_host_icon', roi=(400, 110, 480, 255))) != 1:
            return None
        x, y, w, h = footer.box
        return x + 4*w//5, y + h//2  # The white continuation arrow, beside E.

    def open_table(self):
        def stage(frame):
            if self.table(frame):
                return 'table'
            if self.dialogue_button(frame) is not None:
                return 'dialogue'
            if frame.scene == 'home' and len(self.nav.text(frame, '^比大小$', (700, 300, 560, 310))) == 1:
                return 'entry'

        _, current = wait_for_frame(self.nav, stage)
        if current == 'table':
            return
        if current == 'entry':
            self.nav.inputs.key(0x45, .12)
        self.nav.inputs.pause(2.5)
        clicked = False
        while True:
            observation = self.nav.observe()
            if self.table(observation):
                return
            if not clicked and (button := self.dialogue_button(observation)):
                self.nav.inputs.click(*button)
                clicked = True
            self.nav.inputs.pause(.2)

    def finished_button(self, observation):
        if not self.nav.vision.match(observation.image, 'high_low_close'):
            return None
        message = r'^已達最高獲得金額[，, ]*遊戲結束$'
        if len(self.nav.text(observation, message, (465, 610, 460, 65))) != 1:
            return None
        ends = self.nav.text(observation, '^結束$', (930, 610, 300, 75))
        return ends[0].box if len(ends) == 1 else None

    def exit_dialogue(self, observation):
        if getattr(observation, 'scene', None) != 'park_dialogue':
            return None
        button = self.dialogue_button(observation)
        if button and len(self.nav.text(observation, r'^今天已經結束了[～~ ]*下次再來玩吧[～~ ]*$', (300, 606, 680, 68))) == 1:
            return button
        return None

    def leave_table(self):
        deadline = time.monotonic()+15
        finished_closed = False
        while time.monotonic() < deadline:
            observation = self.nav.observe()
            if observation.scene == 'home':
                return self.nav.wait_for({'home'}, timeout=5)
            if button := self.exit_dialogue(observation):
                self.nav.inputs.click(*button)
                return self.nav.wait_for({'home'}, timeout=15)
            close = self.nav.vision.match(observation.image, 'high_low_close')
            if close is not None and self.table(observation):
                x, y, w, h = close.box
                self.nav.inputs.click(x+w//2, y+h//2)
                return self.nav.wait_for({'home'}, timeout=20)
            if not finished_closed and (button := self.finished_button(observation)):
                x, y, w, h = button
                self.nav.inputs.click(x+w//2, y+h//2)
                finished_closed = True
                deadline = time.monotonic()+20
            self.nav.inputs.pause(.2)
        self.nav.save(observation, 'high-low-exit-unconfirmed')
        raise NavigationError('比大小已停止，未確認安全的離開牌桌按鈕')

    def run(self, config):
        if 'high_low' in self.nav.daily_attempts.attempted_tasks():
            current = self.nav.observe()
            if self.finished_button(current) or self.exit_dialogue(current):
                returned = self.leave_table()
                evidence = self.nav.save(returned, 'high-low-returned-home')
                return TaskResult(TaskStatus.COMPLETE, '已關閉原有比大小結算並返回樂園', evidence=evidence)
            raise DailyUnavailable('比大小本遊戲日已有嘗試紀錄')
        path = self.root / 'config/modules.json'
        settings = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        python = Path(settings.get('python', self.root / 'runtime/modules/python.exe'))
        modules = Path(settings.get('module_root', self.root / 'upstream/holodori/components'))
        if not python.is_file() or not (modules / 'high_low/auto_bot.py').is_file():
            raise ConfigurationError('比大小獨立模組執行環境尚未準備')
        current = self.nav.observe()
        if not self.table(current) and self.dialogue_button(current) is None:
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
            outcome = worker.run(config, timeout=1800, stop_grace=2, on_ready=ready)
            result = outcome.evidence.get('result', {})
            credited, wins = result.get('credited'), result.get('wins')
            reason = result.get('reason')
            if (attempt is None or type(credited) is not int or credited < 0 or type(wins) is not int or wins < 0
                    or reason not in {'cap', 'phases'} or (reason == 'phases' and config.strategy != 'aggressive')):
                raise NavigationError('比大小未回報有效的結算或上限證據')
            evidence = self.nav.save(self.nav.observe(), 'high-low-stopped')
            attempt.finish(evidence=evidence)
            message = f'比大小已確認 {wins} 次入帳，共 {credited} 枚硬幣'
            self.progress(TaskResult(TaskStatus.RUNNING, message, wins, evidence))
            self.leave_table()
            return TaskResult(TaskStatus.COMPLETE, message, wins, evidence)
        except Exception as error:
            if attempt is not None and attempt.record['state'] == 'pending':
                attempt.finish(error=error)
            raise

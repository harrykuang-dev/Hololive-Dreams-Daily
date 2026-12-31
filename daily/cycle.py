from datetime import date
import json
from pathlib import Path

from .actions import RunDailyTask
from .calendar import game_day, work_round_key
from .contracts import TaskConfig, TaskResult, TaskStatus
from .live import SoloLiveRunner
from .navigation import NavigationError, SessionDisplaced
from .resources import read_energy_balance
from .rotation import verify_leader
from .settings import setting_node


ROLES = """空 蘿蔔子 AZKi 巫女 彗星 亞綺 心 吹雪 祭 綾目 巧可 昴 澪 小粥 沁音 佩克拉 芙蕾雅 諾艾爾 瑪琳 綿芽 永遠 璐娜 菈米 音音 牡丹 波爾卡 拉普拉斯 琉依 小夜璃 伊呂波 Risu Moona Iofi Ollie Anya Reine Zeta Kaela Kobo Calliope Kiara Ina'nis IRyS Kronii Baelz Shiori Bijou Nerissa Fuwawa Mococo 奏 莉莉華 螺鈿 一""".split()


def check_previous(data):
    results = data / 'daily/results'
    for path in sorted(results.glob('*.json'), reverse=True):
        result = json.loads(path.read_bytes())['result']
        if result['status'] == 'running' or result.get('pending_round'):
            raise NavigationError(f'前次操作尚未結算：{path.name}')
        break


def split_live(available):
    return min(5, (available + 1) // 2), min(5, available // 2)


def stable_energy(nav, frame, scene):
    previous = None
    for _ in range(8):
        if frame.scene != scene:
            raise NavigationError('體力確認期間頁面已變更')
        balance = read_energy_balance(nav, frame)
        if balance.permits(0) and balance == previous:
            nav.recording.mark('cycle_energy', scene=scene, available=balance.available)
            return balance.available
        previous = balance
        nav.inputs.pause(.25)
        frame = nav.observe()
    raise NavigationError('無法穩定確認體力')


class CycleAction(RunDailyTask):
    def __init__(self, target, directory):
        super().__init__(record=True)
        self.day = game_day(target)
        self.folder = Path(directory) / 'cycles' / self.day
        self.folder.mkdir(parents=True, exist_ok=True)
        self.role = ROLES[(date.fromisoformat(self.day) - date(2026, 12, 31)).days % len(ROLES)]
        self.reserve_path = self.folder / 'multi-budget'
        self.multi = int(self.reserve_path.read_text('ascii')) if self.reserve_path.exists() else 0
        if not 0 <= self.multi <= 5:
            raise ValueError('Invalid multiplayer budget')
        self.work_round = target

    def tasks(self):
        for step, name in [('start', 'connect'), ('work', 'holowork'), ('home', 'connect'),
                           ('role', 'connect'), ('gifts', 'park_gifts'), ('leader', 'connect'),
                           ('solo', 'solo_live'), ('cards', 'high_low'), ('cook', 'daily_routine'),
                           ('jump', 'jump_rope'), ('multi', 'multi_live'), ('rewards', 'rewards'),
                           ('drain_live', 'solo_live'), ('drain_jump', 'jump_rope'), ('end', 'connect')]:
            self.step = step
            daily = step not in {'start', 'work', 'home', 'drain_live', 'drain_jump', 'end'}
            marker = self.folder / step
            if daily and marker.exists():
                continue
            if daily and step in {'solo', 'jump'}:
                marker.touch(exist_ok=False)
            override = {}
            if name in {'solo_live', 'multi_live'}:
                override[setting_node(name, 'rounds')] = {'custom_action_param': {'rounds': '1'}}
            self.finished = False
            print('Cycle', self.day, step, flush=True)
            yield name, override
            if daily and self.finished:
                marker.touch()

    def execute(self, navigator, config, *, progress):
        ledger = navigator.daily_attempts
        if game_day(ledger.clock()) != self.day:
            raise NavigationError('遊戲已換日')
        navigator.recording.mark('cycle_step', step=self.step, day=self.day)
        result = self.perform(navigator, config, progress)
        if result.pending_round:
            return TaskResult(TaskStatus.FAILED, result.reason, result.completed_rounds,
                              result.evidence, pending_round=True)
        self.finished = result.status == TaskStatus.COMPLETE
        return result

    def perform(self, nav, config, progress):
        step = self.step
        run = super().execute

        def done(message):
            return TaskResult(TaskStatus.COMPLETE, message)

        if step in {'start', 'home', 'end'}:
            return run(nav, config, progress=progress)
        if step == 'work':
            try:
                return run(nav, config, progress=progress)
            except SessionDisplaced:
                ledger = nav.daily_attempts
                key = work_round_key(self.work_round, ledger.clock())
                if key in ledger.attempted_tasks():
                    raise
                nav.inputs.release_all()
                nav.recording.mark('holowork_login_recovery', key=key)
                nav.wait_for({'home'}, timeout=150, startup=True)
                return run(nav, config, progress=progress)
        if step == 'rewards':
            nav.to_home()
        if step == 'role':
            nav.change_park_role(self.role)
            return done('已切換角色 ' + self.role)
        if step == 'leader':
            nav.to_home()
            verify_leader(nav, self.role)
            return done('已核對隊長 ' + self.role)
        if step == 'solo':
            available = stable_energy(nav, nav.to_solo_setup(), 'solo_setup')
            cost, self.multi = split_live(available)
            self.reserve_path.write_text(str(self.multi), encoding='ascii')
            if not cost:
                return done('沒有 Live 體力')
            config = TaskConfig('solo_live', multiplier=cost, resource_budget=cost)
        if step == 'multi':
            if not self.multi:
                return done('沒有預留多人 Live 體力')
            config = TaskConfig('multi_live', multiplier=self.multi, resource_budget=self.multi)

            def report_multi(value):
                if value.completed_rounds and not value.pending_round:
                    (self.folder / 'multi').touch()
                progress(value)

            return run(nav, config, progress=report_multi)
        if step == 'jump':
            config = TaskConfig('jump_rope', rounds=3, multiplier=2, resource_budget=90)
        if step == 'cook':
            return self.run_routine(nav, config, progress, resume_steps=['cooking'])
        if step == 'cards':
            if 'high_low' in nav.daily_attempts.attempted_tasks() and 'high_low' not in nav.daily_attempts.completed_tasks():
                raise NavigationError('比大小有未確認紀錄，未重複投注')
            for _ in range(5):
                if 'high_low' in nav.daily_attempts.completed_tasks():
                    return done('已核對今日比大小上限紀錄')
                nav.to_home()
                nav.open_notifications()
                result = run(nav, config, progress=progress)
                if result.status != TaskStatus.COMPLETE or result.pending_round:
                    return result
            if 'high_low' not in nav.daily_attempts.completed_tasks():
                raise NavigationError('比大小尚未確認今日上限')
            return result
        if step == 'drain_live':
            available = stable_energy(nav, nav.to_solo_setup(), 'solo_setup')
            if not available:
                return done('Live 體力為 0')
            budget = min(available + 1, 11)
            return SoloLiveRunner(nav, progress).run(
                TaskConfig('solo_live', rounds=3, resource_budget=budget), drain=True)
        if step == 'drain_jump':
            previous = None
            for number in range(5):
                frame = nav.to_minigame_setup('jump_rope')
                available = stable_energy(nav, frame, 'jump_setup')
                if available < 15:
                    return TaskResult(TaskStatus.COMPLETE, f'小遊戲剩餘 {available}，不足 15', number)
                if number == 4 or previous is not None and available >= previous:
                    raise NavigationError('小遊戲體力未下降或超出清體力局數')
                previous = available
                multiplier = 2 if available >= 30 else 1
                options = TaskConfig('jump_rope', multiplier=multiplier,
                                     resource_budget=15 * multiplier, score_limit=10)
                result = run(nav, options, progress=progress)
                if result.status != TaskStatus.COMPLETE or result.pending_round:
                    return result
        return run(nav, config, progress=progress)

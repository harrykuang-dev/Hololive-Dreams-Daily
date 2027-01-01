"""Multiplayer Live with one independently supervised start per round."""
import time

import cv2
import numpy as np

from .auto_deadline import AutoDeadline, CountdownObservation
from .auto_supervisor import AutoGuardError
from .contracts import TaskResult, TaskStatus
from .guarded_click import GuardedClickError, LIVE_START_ROI
from .inputs import Cancelled, InputFailure, Inputs
from .live import LiveControls, read_covered_next
from .live_validation import LiveBlocked, LiveUnconfirmed, validate_live_start
from .navigation import NavigationError, wait_for_frame
from .resources import EnergySettings, ResourceUnavailable, read_energy_balance, read_setup_cost
from .vision import DIFFICULTY_CENTERS, selected_difficulty
from .window_placement import restore_game_window, settlement_obstruction


NEXT_ROI = (1060, 620, 180, 75)
RESULT_ORDER = ('group', 'auto', 'rewards', 'member_exp', 'event')
SONG_AUTO_ROI = (718, 608, 108, 61)
REPLAY_ROI = (395, 390, 195, 100)


def settlement_stars(image):
    if image is None or image.shape != (720, 1280, 3):
        return False
    sky = image[:320:3, ::3].max(axis=2)
    if (sky < 32).mean() < .93 or (sky > 120).sum() < 25:
        return False
    for lane in (image[420:460, 550:730], image[650:710, 400:880]):
        b, g, r = cv2.mean(lane)[:3]
        if not (50 < b < 85 and 35 < g < 65 and r < 25 and b > g):
            return False
    return True


def include_auto_checked(image):
    control = image[109:136, 939:965]
    if control.shape != (27, 26, 3):
        return False
    high, low = control.max(axis=2), control.min(axis=2)
    fill = (high >= 170) & (high-low >= 45)
    mark = low > 220
    if fill.mean() < .45 or not .09 < mark.mean() < .31:
        return False
    for stroke in (4, 5):
        expected = np.zeros(mark.shape, np.uint8)
        cv2.polylines(expected, [np.array([[6, 13], [11, 18], [20, 9]], np.int32)], False, 1, stroke)
        overlap = 2 * (mark & (expected > 0)).sum() / (mark.sum() + expected.sum())
        if overlap >= .75:
            return True
    return False


def exact(nav, frame, label, roi):
    hits = nav.text(frame, label, roi)
    return hits[0] if len(hits) == 1 else None


def center(hit):
    x, y, width, height = hit.box
    return x + width // 2, y + height // 2


class MultiplayerLiveRunner:
    def __init__(self, navigator, supervisor, progress=lambda _result: None):
        self.nav, self.supervisor, self.progress = navigator, supervisor, progress
        self.controls = LiveControls(navigator)
        self._reported_disconnect = False

    def prepare_energy(self, config, budget):
        setup = self.nav.to_solo_setup()
        balance = read_energy_balance(self.nav, setup)
        if not balance.permits(config.multiplier, budget):
            raise ResourceUnavailable(f'多人 Live 每局需要 {config.multiplier}，現有體力 {balance.available}')
        if read_setup_cost(self.nav, setup) != config.multiplier:
            EnergySettings(self.nav).configure('solo_live', config.multiplier, budget,
                                               required_cost=config.multiplier)

    def run(self, config):
        completed, pending, evidence = 0, False, None
        budget = config.resource_budget
        try:
            if config.entry_only:
                raise LiveBlocked('入口驗證模式不會開始多人 Live')
            self.prepare_energy(config, budget)
            self.nav.to_multi_portal()
            for number in range(1, config.rounds + 1):
                replay = number > 1
                guard = self.supervisor()
                try:
                    guard.prepare()
                    # Read the replay dialog directly on a fresh frame. The global
                    # classifier spends its OCR budget on unrelated screens here.
                    if replay:
                        frame, button = wait_for_frame(self.nav, self.replay_button, capture=self.nav.capture_frame)
                    else:
                        frame, button = wait_for_frame(self.nav, lambda frame: self.match_button(frame, config, budget))
                    pending = True
                    self.progress(TaskResult(TaskStatus.RUNNING, f'準備多人 Auto Live 第 {number} 局',
                                             completed, evidence, pending_round=True))
                    guard.match(*center(button), captured_at=frame.captured_at)
                    state = self.ready(config, budget, guard)
                finally:
                    guard.close()
                if budget is not None:
                    budget -= state.effective_cost
                self.progress(TaskResult(TaskStatus.RUNNING, f'已確認第 {number} 局多人 Live 的內建 Auto，等待結算',
                                         completed, evidence, pending_round=True))
                def confirmed(frame):
                    nonlocal completed, pending, evidence
                    evidence = self.nav.save(frame, 'multi-auto-result')
                    completed += 1
                    pending = False
                    self.progress(TaskResult(TaskStatus.RUNNING, f'已確認 {completed} 局多人 Auto Live',
                                             completed, evidence))

                frame = self.finish_result(confirmed)
                self.nav.save(frame, 'multi-live-replay')
                if number < config.rounds:
                    # The replay button immediately rematches. The next ready screen
                    # must verify actual balance and Auto again before starting.
                    if (state.resource.available - state.effective_cost < config.multiplier
                            or budget is not None and budget < config.multiplier
                            or state.auto.remaining <= 1):
                        raise ResourceUnavailable('剩餘體力、預算或 Auto 次數不足，已停在再玩一次選單')
            return TaskResult(TaskStatus.COMPLETE, f'已完成 {completed} 局多人 Auto Live', completed, evidence)
        except ResourceUnavailable as error:
            return TaskResult(TaskStatus.SKIPPED if not pending else TaskStatus.FAILED,
                              str(error), completed, evidence, pending_round=pending)
        except Cancelled:
            return TaskResult(TaskStatus.CANCELLED, '已停止多人 Live', completed, evidence, pending_round=pending)
        except (NavigationError, InputFailure, AutoGuardError, GuardedClickError) as error:
            return TaskResult(TaskStatus.FAILED, str(error), completed, evidence, pending_round=pending)

    def match_button(self, frame, config, budget):
        if frame.scene != 'multi_portal':
            return None
        resource = read_energy_balance(self.nav, frame)
        if not resource.permits(0):
            return None
        if not resource.permits(config.multiplier, budget):
            raise ResourceUnavailable(f'多人 Live 體力或本次消耗上限不足，每局需要 {config.multiplier}，現有體力 {resource.available}')
        label = exact(self.nav, frame, r'^包含\s*AUTO$', (970, 100, 122, 45))
        if label is None:
            return None
        if not include_auto_checked(frame.image):
            raise LiveBlocked('請先勾選多人選單的「包含 AUTO」')
        return exact(self.nav, frame, r'^GRADE$', (892, 233, 245, 70))

    def ready(self, config, budget, guard):
        voted, last_timer, last_issue = False, {}, None
        reported_ready_wait = False
        selections, last_selection = 0, None
        while True:
            guard.check()
            frame = self.nav.observe(multiplayer=True)
            if frame.scene == 'multi_ready':
                timer = self.controls.read_timer(frame)
                if timer is not None:
                    if not voted:
                        raise LiveBlocked('未在多人選曲頁確認並點擊「自動設定」')
                    slot = selected_difficulty(frame.image)
                    if slot != len(DIFFICULTY_CENTERS) - 1:
                        if not reported_ready_wait:
                            guard.observe(CountdownObservation('multi_ready', frame.captured_at,
                                                               remaining_seconds=timer, waiting_for_read=True))
                            reported_ready_wait = True
                        if (slot is not None and timer > AutoDeadline.MARGIN + 2 and selections < 2
                                and (last_selection is None or frame.captured_at - last_selection >= 1)
                                and exact(self.nav, frame, '決定$', LIVE_START_ROI)):
                            guard.click(DIFFICULTY_CENTERS[-1], 640, captured_at=frame.captured_at)
                            selections += 1
                            last_selection = frame.captured_at
                        self.nav.inputs.pause(.08)
                        continue
                    try:
                        if timer > AutoDeadline.MARGIN + 2:
                            return self.controls.start(config, budget, auto_supervisor=guard, observation=frame,
                                                       remaining_seconds=timer)
                        # The game starts its own countdown. A missing read does
                        # not abandon the room or authorize a click.
                        proof = validate_live_start(config, self.controls.read(frame), budget)
                    except LiveUnconfirmed as error:
                        if str(error) != last_issue:
                            last_issue = str(error)
                            if recording := getattr(self.nav, 'recording', None):
                                recording.mark('multi_ready_unconfirmed', reason=last_issue, seconds=timer)
                    else:
                        if recording := getattr(self.nav, 'recording', None):
                            recording.mark('multi_auto_countdown_verified', seconds=timer,
                                           cost=proof.state.effective_cost, auto_remaining=proof.state.auto.remaining)
                        return proof.state
                if not reported_ready_wait:
                    guard.observe(CountdownObservation('multi_ready', frame.captured_at, remaining_seconds=timer,
                                                       waiting_for_read=True))
                    reported_ready_wait = True
            else:
                vote = self.automatic_song(frame) if not voted else None
                scene = ('multi_song_select' if vote is not None else
                         'multi_waiting' if self.waiting(frame) else None)
                if scene is not None:
                    timer = self.controls.read_timer(frame)
                    if timer is not None and 0 < timer < last_timer.get(scene, 31):
                        last_timer[scene] = timer
                        guard.observe(CountdownObservation(scene, frame.captured_at, remaining_seconds=timer))
                    if vote is not None and timer is not None and timer > 2:
                        guard.click(*center(vote), captured_at=frame.captured_at)
                        voted = True
            self.nav.inputs.pause(.08)

    def automatic_song(self, frame):
        if frame.scene not in ('song_select', None):
            return None
        heading = exact(self.nav, frame, r'^搜尋$', (640, 24, 155, 56))
        featured = exact(self.nav, frame, r'^精選$', (849, 602, 180, 74))
        if not heading or not featured:
            return None
        return exact(self.nav, frame, r'^自動設[定置]$', SONG_AUTO_ROI)

    def waiting(self, frame):
        if frame.scene not in (None, 'song_select'):
            return False
        return bool(exact(self.nav, frame, r'^多人等待室$', (80, 38, 245, 55))
                    and exact(self.nav, frame, r'^(?:∴\s*)?[參参]加者選曲中$', (540, 3, 225, 55)))

    def replay_button(self, frame):
        title = exact(self.nav, frame, r'^要繼續遊玩嗎\s*[？?]?$', (502, 135, 270, 59))
        exit_button = exact(self.nav, frame, r'^退出(?:\s*遊戲)?$', (753, 400, 120, 80))
        if title is None or exit_button is None:
            return None
        return exact(self.nav, frame, r'^再玩一次(?:\s*相同遊戲)?$', REPLAY_ROI)

    def result_page(self, frame):
        buttons = self.nav.text(frame, r'^(?:[→➜]\s*)?下一步$', NEXT_ROI)
        if not buttons and frame.scene in ('live_result', None):
            buttons = read_covered_next(self.nav, frame, compact=True)
        if len(buttons) != 1:
            return None, None
        button = buttons[0]
        if exact(self.nav, frame, r'^獲得活動獎勵$', (660, 132, 205, 58)) or (
                exact(self.nav, frame, r'^獲得活動獎勵$', (630, 174, 240, 58))
                and exact(self.nav, frame, r'^SCORE$', (635, 119, 275, 62))):
            return 'event', button
        if exact(self.nav, frame, r'^成員\s*EXP(?:\s+[0-9]+)?$', (206, 112, 215, 60)):
            return 'member_exp', button
        total = exact(self.nav, frame, r'^MULTI\s*SCORE$', (285, 6, 250, 56))
        if total is None:
            return None, None
        if exact(self.nav, frame, r'^AUTO\s*LIVE$', (755, 308, 225, 65)):
            return 'auto', button
        if exact(self.nav, frame, r'^分數獎勵$', (600, 234, 160, 56)):
            return 'rewards', button
        if self.group_scores(frame):
            return 'group', button
        return None, None

    def group_scores(self, frame):
        scores = self.nav.text(frame, r'^[0-9]{7,9}$', (65, 539, 1150, 51))
        labels = self.nav.text(frame, r'^已中[斷断]$', (40, 166, 1200, 65))

        def slots(items):
            return {index for item in items for index in range(5)
                    if abs(center(item)[0] - (155 + 235 * index)) < 80}

        lost = slots(labels)
        active = slots([s for s in scores if s.text.strip('0')]) - lost
        if lost and active and not self._reported_disconnect:
            self.mark('multi_disconnected', count=len(lost))
            self._reported_disconnect = True
        return len(scores) >= 3 or bool(active and len(lost | active) == 5)

    def mark(self, event, **values):
        if getattr(self.nav, 'recording', None):
            self.nav.recording.mark(event, **values)

    def obstruction(self, x, y):
        hwnd = getattr(getattr(self.nav, 'recording', None), 'hwnd', None)
        if not hwnd:
            return False, None
        return settlement_obstruction(hwnd, getattr(self.nav, '_placement', None), x, y)

    def click_next(self, target):
        def verify():
            if self.obstruction(*target)[0]:
                raise NavigationError('多人結算按鈕遭遮擋，未點擊')

        if isinstance(self.nav.inputs, Inputs):
            self.nav.inputs.click(*target, before_post=verify)
            self.nav.inputs.clear_footer()
        else:
            self.nav.inputs.click(*target)

    def finish_result(self, confirmed, timeout=900):
        self._shifted = False
        self._reported_disconnect = False
        try:
            return self.wait_result(confirmed, timeout)
        finally:
            if self._shifted:
                restore_game_window(self.nav.recording.hwnd, self.nav._placement, lambda: False)
                self.mark('multi_window_restored')

    def wait_result(self, confirmed, timeout):
        deadline = time.monotonic() + timeout
        star_frames = 0
        current = None
        clicked_at, retried = 0, False
        auto_proven = False
        closed = {}
        dialogs = {'holowork_get': 'received_reward_button', 'live_achievement': 'live_achievement_button',
                   'live_rank_up': 'live_rank_up_button'}
        while time.monotonic() < deadline:
            frame = self.nav.observe()
            if current is None and settlement_stars(getattr(frame, 'image', None)):
                star_frames += 1
                if star_frames == 3:
                    self.mark('multi_waiting_for_scores')
                    if timeout == 900:
                        deadline += 300
                self.nav.inputs.pause(.4)
                continue
            if star_frames < 3:
                star_frames = 0
            if current is not None and frame.scene in dialogs:
                attempts, last_click = closed.get(frame.scene, (0, 0))
                if not attempts or (frame.scene == 'live_achievement' and attempts == 1
                                    and time.monotonic() - last_click >= 3):
                    button = getattr(self.nav, dialogs[frame.scene])(frame)
                    if button is not None:
                        x, y, w, h = button
                        self.nav.inputs.click(int(x+w/2), int(y+h/2))
                        closed[frame.scene] = (attempts + 1, time.monotonic())
                        deadline = time.monotonic() + 30
                self.nav.inputs.pause(.15)
                continue
            if self.replay_button(frame) is not None:
                if not auto_proven:
                    raise NavigationError('未確認多人 AUTO LIVE 成績，已停在再玩一次選單')
                return frame

            page, next_button = self.result_page(frame)
            target = center(next_button) if page else (1130, 653)
            blocked, shift = self.obstruction(*target) if page or current is None else (False, None)
            if blocked:
                if shift and not self._shifted and (page or (
                        exact(self.nav, frame, r'^MULTI\s*SCORE$', (285, 6, 250, 56))
                        and self.group_scores(frame))):
                    self.nav.inputs.check()
                    self._shifted = True
                    restore_game_window(self.nav.recording.hwnd, shift, self.nav.inputs.stopping)
                    self.mark('multi_window_shifted', left=shift.left)
                self.nav.inputs.pause(.25)
                continue
            if page is not None:
                next_index = RESULT_ORDER.index(page)
                if current is None or next_index > RESULT_ORDER.index(current):
                    if next_index > RESULT_ORDER.index('auto') and not auto_proven:
                        raise NavigationError('未確認多人 AUTO LIVE 成績，停止結算')
                    if page == 'auto':
                        confirmed(frame)
                        auto_proven = True
                    current, retried = page, False
                    closed.clear()
                    self.click_next(target)
                    clicked_at = time.monotonic()
                    deadline = clicked_at + 30
                elif page == current and not retried and time.monotonic() - clicked_at >= 4:
                    self.click_next(target)
                    retried = True
            self.nav.inputs.pause(.12 if current is not None else .35)
        self.nav.save(frame, 'multi-live-settlement-timeout')
        raise NavigationError('未確認多人 Live 結算或再玩一次的畫面')

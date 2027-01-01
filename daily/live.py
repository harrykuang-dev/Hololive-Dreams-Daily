"""Game-provided Auto checks at the actual Live start/ready boundary."""
from __future__ import annotations

from dataclasses import asdict, replace
import time

import cv2
import numpy as np

from .contracts import TaskResult, TaskStatus
from .guarded_click import LIVE_START_ROI
from .inputs import Cancelled, InputFailure
from .navigation import NavigationError, wait_for_frame
from .resources import (EnergySettings, ResourceUnavailable, read_one, read_setup_cost,
                        read_energy_balance, record_post_round_energy)
from .vision import parse_remaining
from .live_validation import LiveBlocked, LiveState, LiveUnconfirmed, validate_live_start
from .auto_deadline import CountdownObservation


def empty_live_team(image):
    if image is None:
        return False
    for center in (491, 651, 811, 971, 1131):
        patch = image[261:315, center-27:center+27]
        if patch.shape != (54, 54, 3):
            return False
        white = cv2.inRange(patch, (215,)*3, (255,)*3)
        shapes = cv2.connectedComponentsWithStats(white)[2][1:]
        if not any(abs(x+w/2-27) < 4 and abs(y+h/2-27) < 4 and 26 <= w <= 32 and
                   26 <= h <= 32 and 330 <= size <= 495 for x, y, w, h, size in shapes):
            return False
        if min(white[24:29, 15:38].mean(), white[15:38, 24:29].mean()) < 200:
            return False
    return True


def read_covered_next(nav, frame, *, compact=False):
    if getattr(frame, 'image', None) is None:
        return []
    arrow = cv2.inRange(frame.image[635:669, 1083:1116], (220,)*3, (255,)*3)
    shapes = cv2.connectedComponentsWithStats(arrow)[2][1:]
    arrows = [area for x, y, w, h, area in shapes
              if 3 <= x <= 11 and 7 <= y <= 15 and 16 <= w <= 24 and 10 <= h <= 19
              and (55 if compact else 65) <= area <= 175]
    if len(arrows) != 1:
        return []
    if compact:
        words = nav.text(frame, '^下一步$', (1116, 638, 62, 31), only_rec=True)
        if words or arrows[0] < 65:
            return words
    first = nav.text(frame, '^下$', (1116, 638, 26, 31), only_rec=True)
    last = nav.text(frame, '^步$', (1159, 638, 27, 31), only_rec=True)
    if len(first) == len(last) == 1 and first[0].text.strip() == '下' and last[0].text.strip() == '步':
        return first
    return []


def live_start_buttons(nav, observation):
    if observation.scene == 'solo_setup' and getattr(observation, 'image', None) is not None:
        label = observation.image[642:666, 1095:1170]
        if label.shape != (24, 75, 3) or np.mean(label.min(axis=2) >= 235) < .05:
            return []
    buttons = nav.text(observation, '決定$', LIVE_START_ROI)
    if buttons or observation.scene != 'solo_setup':
        return buttons
    return nav.text(observation, '^決定$', (1125, 640, 49, 30), only_rec=True)


class LiveControls:
    def __init__(self, navigator):
        self.nav = navigator

    def read(self, observation):
        if observation.scene not in ('solo_setup', 'multi_ready'):
            raise LiveBlocked('目前不是 Live 開始前設定畫面')
        solo = observation.scene == 'solo_setup'
        count_roi = (420, 585, 180, 43) if solo else (145, 585, 150, 43)
        switch = self.nav.vision.match(observation.image, 'solo_auto_on') if solo and getattr(observation, 'image', None) is not None else None
        shifted = switch is not None and switch.box[0] >= 560
        if shifted:
            count_roi = (492, 585, 185, 43)
        remaining = read_one(self.nav, observation, '[0-9]', count_roi)
        if parse_remaining(remaining) is None:
            # The localized prefix can be misread; retry only the numeric field.
            roi = (500, 588, 49, 37) if solo else (205, 588, 49, 37)
            pattern = '^[0-9]+(?:[.][0-9]+)?[KkMm萬]?$'
            if shifted:
                hits = self.nav.text(observation, pattern, (558, 590, 53, 33), only_rec=True)
                remaining = hits[0].text if len(hits) == 1 else None
            else:
                remaining = read_one(self.nav, observation, pattern, roi)
        auto = self.nav.vision.auto(observation.image, observation.scene, remaining,
                                    captured_at=observation.captured_at)
        balance = read_energy_balance(self.nav, observation)
        cost = read_setup_cost(self.nav, observation, multiplayer=not solo)
        return LiveState(auto, balance, cost)

    def read_timer(self, observation):
        if observation.scene == 'multi_ready' and getattr(observation, 'image', None) is not None:
            labels = self.nav.text(observation, r'^[0-9]{1,2}$', (1190, 46, 60, 39), only_rec=True)
        else:
            labels = self.nav.text(observation, r'^[0-9]{1,2}$', (1170, 35, 100, 60))
        timer = None
        if len(labels) == 1:
            value = labels[0].text.strip()
            if value.isascii() and value.isdecimal() and 0 <= int(value) <= 30:
                timer = int(value)
        return timer

    def start(self, config, budget_remaining=None, *, energy=None, auto_supervisor=None,
              observation=None, remaining_seconds=None):
        if config.entry_only:
            raise LiveBlocked('入口驗證模式不會開始 Live')
        if config.task == 'multi_live' and auto_supervisor is None:
            raise LiveBlocked('多人 Live 必須先啟用獨立 Auto 監督程序')
        if budget_remaining is None:
            budget_remaining = config.resource_budget
        expected = {'solo_live': 'solo_setup', 'multi_live': 'multi_ready'}.get(config.task)
        if observation is None:
            observation = self.nav.observe()
        if expected is None:
            raise LiveBlocked('不支援此 Live 任務')
        if observation.scene != expected:
            raise LiveUnconfirmed('尚未確認 Live 開始畫面')
        if expected == 'solo_setup' and empty_live_team(getattr(observation, 'image', None)):
            raise LiveBlocked('目前隊伍的五個卡位均為空，未開始演出')
        buttons = live_start_buttons(self.nav, observation)
        if len(buttons) != 1:
            raise LiveUnconfirmed('無法唯一確認 Live 決定按鈕')
        state = self.read(observation)
        proof = validate_live_start(config, state, budget_remaining, energy=energy)
        state = proof.state
        recording = getattr(self.nav, 'recording', None)
        if recording is not None:
            recording.mark('live_start_verified', task=config.task, auto=asdict(state.auto),
                           resource=asdict(state.resource), cost=state.effective_cost, displayed_cost=state.cost,
                           nominal_cost=energy.cost if energy is not None else state.cost,
                           empty_energy_policy_verified=proof.empty_policy_verified,
                           partial_energy_policy_verified=proof.partial_policy_verified,
                           budget_remaining=budget_remaining)
        x, y, w, h = buttons[0].box
        if auto_supervisor is None:
            self.nav.inputs.click(int(x+w/2), int(y+h/2), before_post=lambda:
                validate_live_start(config, state, budget_remaining, energy=energy))
        else:
            validate_live_start(config, state, budget_remaining, energy=energy)
            if remaining_seconds is not None:
                auto_supervisor.observe(CountdownObservation(
                    state.auto.scene, state.auto.captured_at, remaining_seconds=remaining_seconds))
            permit = auto_supervisor.prepare_start(config, state, budget_remaining, energy=energy)
            timer = {} if remaining_seconds is None else {'remaining_seconds': remaining_seconds}
            auto_supervisor.perform_start(permit, int(x+w/2), int(y+h/2), **timer)
        return state


class SoloLiveRunner:
    def __init__(self, navigator, progress=lambda result: None):
        self.nav, self.progress = navigator, progress
        self.controls = LiveControls(navigator)

    def next_buttons(self, observation):
        if observation.scene != 'live_result':
            return []
        buttons = self.nav.text(observation, '下一步$', (1020, 610, 230, 100))
        if not buttons:
            # Event button art can make the detector omit the first glyph in
            # a wide crop. Retry the fixed full label, never accept just 一步.
            buttons = [item for item in self.nav.text(observation, '^下一步$', (1105, 630, 95, 50))
                       if getattr(item, 'text', '').strip() == '下一步']
        return buttons or read_covered_next(self.nav, observation)

    def run(self, config, *, drain=False):
        completed, spent, pending, evidence = 0, 0, False, None
        try:
            for number in range(1, config.rounds+1):
                setup = self.nav.to_solo_setup()
                budget = None if config.resource_budget is None else config.resource_budget-spent
                if drain:
                    setup, balance = self.stable_balance(setup)
                    if balance.available == 0:
                        evidence = self.nav.save(setup, 'solo-live-drained')
                        return TaskResult(TaskStatus.COMPLETE, '已確認單人 Live 體力為 0', completed, evidence)
                    if budget is None or not 0 < balance.available <= budget:
                        raise ResourceUnavailable(f'單人 Live 尚有 {balance.available}/{balance.capacity}，本輪剩餘上限 {budget}')
                    # Five is already verified in gameplay. Re-read the
                    # balance and spend the remainder after the first song.
                    config = replace(config, multiplier=min(5, balance.available))
                options = {} if not drain else {'required_cost': config.multiplier}
                energy = EnergySettings(self.nav).configure('solo_live', config.multiplier, budget, **options)
                self.progress(TaskResult(TaskStatus.RUNNING, f'準備開始第 {number} 局 Auto Live',
                                         completed, evidence, pending_round=True))
                pending = True
                _, state = wait_for_frame(self.nav, lambda frame: self.controls.start(
                    config, budget, energy=energy, observation=frame))
                spent += state.effective_cost
                self.progress(TaskResult(TaskStatus.RUNNING, f'第 {number} 局由遊戲內建 Auto 遊玩中',
                                         completed, evidence, pending_round=True))
                result = self.wait_auto_result()
                evidence = self.nav.save(result, 'solo-auto-result')
                completed += 1
                pending = False
                self.progress(TaskResult(TaskStatus.RUNNING, f'已確認 {completed} 局 Auto Live 結果',
                                         completed, evidence))
                returned = self.finish_result(result)
                if drain:
                    setup = self.nav.to_solo_setup()
                    setup, after = self.stable_balance(setup)
                    record_post_round_energy(self.nav, setup, task='solo_live', round_number=number)
                    if (after.capacity != state.resource.capacity
                            or after.available >= state.resource.available):
                        raise ResourceUnavailable(f'結算後體力為 {after.available}/{after.capacity}，未確認體力下降')
                    if after.available == 0:
                        evidence = self.nav.save(setup, 'solo-live-drained')
                        return TaskResult(TaskStatus.COMPLETE, '已確認單人 Live 體力為 0', completed, evidence)
                else:
                    record_post_round_energy(self.nav, returned, task='solo_live', round_number=number)
            if drain:
                raise ResourceUnavailable('已達本輪局數上限，單人 Live 體力仍未歸零')
            return TaskResult(TaskStatus.COMPLETE, f'已完成 {completed} 局遊戲內建 Auto Live', completed, evidence)
        except (LiveBlocked, ResourceUnavailable) as error:
            return TaskResult(TaskStatus.SKIPPED, str(error), completed, evidence)
        except Cancelled:
            return TaskResult(TaskStatus.CANCELLED, '已停止；進行中的 Auto Live 結果尚未確認' if pending else '已停止',
                              completed, evidence, pending_round=pending)
        except (NavigationError, InputFailure) as error:
            reason = str(error)+('；已送出開始操作，本局結果尚未確認' if pending else '')
            return TaskResult(TaskStatus.FAILED, reason, completed, evidence, pending_round=pending)

    def stable_balance(self, observation):
        previous = None
        while True:
            balance = read_energy_balance(self.nav, observation) if observation.scene == 'solo_setup' else None
            if balance is not None and balance.permits(0):
                if balance == previous:
                    return observation, balance
                previous = balance
            else:
                previous = None
            self.nav.inputs.pause(.2)
            observation = self.nav.observe()

    def wait_auto_result(self, timeout=600):
        deadline = time.monotonic()+timeout
        transition_deadline = time.monotonic()+15
        download_confirmed = False
        while True:
            observation = self.nav.observe()
            if (observation.scene == 'game_update' and not download_confirmed
                    and time.monotonic() < transition_deadline):
                button = self.nav.game_update_button(observation)
                if button is not None and time.monotonic() < transition_deadline:
                    x, y, w, h = button
                    self.nav.inputs.click(int(x+w/2), int(y+h/2))
                    download_confirmed = True
            if observation.scene == 'live_result':
                auto = self.nav.text(observation, '^AUTO LIVE$', (650, 180, 530, 330))
                if len(auto) == 1:
                    return observation
            if (time.monotonic() >= transition_deadline and
                    observation.scene in {'home', 'live_portal', 'song_select', 'solo_setup'}):
                self.nav.save(observation, 'live-returned-without-result')
                raise NavigationError('Live 已返回選單，但未確認 Auto Live 結果')
            if time.monotonic() >= deadline:
                self.nav.save(observation, 'live-result-timeout')
                raise NavigationError('等待 Auto Live 結果逾時')
            # Deliberately no gameplay input. The game owns every rhythm note.
            self.nav.inputs.pause(.5)

    def finish_result(self, observation):
        for _ in range(8):
            if observation.scene in {'live_portal', 'song_select', 'solo_setup'}:
                return observation
            if observation.scene not in {'live_result', 'holowork_get', 'live_achievement', 'live_rank_up', None}:
                raise NavigationError('Live 結果畫面不符')
            observation, buttons = self.wait_next_button(observation)
            if not buttons:
                return observation
            before = observation.image[180:580, 600:1200].copy()
            x, y, w, h = buttons[0].box
            self.nav.inputs.click(int(x+w/2), int(y+h/2))
            deadline = time.monotonic()+45
            retry_after, retried = time.monotonic()+4, False
            while True:
                updated = self.nav.observe()
                if updated.scene in {'holowork_get', 'live_achievement', 'live_rank_up', None}:
                    updated, _ = self.wait_next_button(updated)
                if updated.scene in {'live_portal', 'song_select', 'solo_setup'}:
                    return updated
                if updated.scene == 'live_result':
                    difference = float(np.mean(cv2.absdiff(before, updated.image[180:580, 600:1200])))
                    if difference > 8 and self.next_buttons(updated):
                        observation = updated
                        break
                    if not retried and time.monotonic() >= retry_after:
                        # Result animations can consume the first Next input to
                        # fast-forward the page. Retry once only after a fresh,
                        # stable result page still exposes the same Next button.
                        stable, next_buttons = self.wait_next_button(updated)
                        if not next_buttons:
                            return stable
                        x, y, w, h = next_buttons[0].box
                        self.nav.inputs.click(int(x+w/2), int(y+h/2))
                        retried = True
                if time.monotonic() >= deadline:
                    self.nav.save(updated, 'live-result-no-progress')
                    raise NavigationError('Live 結果未能穩定進入下一頁')
                self.nav.inputs.pause(.12)
        raise NavigationError('Live 結果頁數已達安全上限')

    def wait_next_button(self, observation):
        deadline = time.monotonic()+15
        stable_since = previous = None
        reward_closed = False
        achievement_clicks = 0
        achievement_retry_at = 0
        rank_up_closed = False
        while True:
            if observation.scene in {'live_portal', 'song_select', 'solo_setup'}:
                return observation, []
            reward = self.nav.received_reward_button(observation)
            achievement = self.nav.live_achievement_button(observation) if reward is None else None
            rank_up = self.nav.live_rank_up_button(observation) if observation.scene == 'live_rank_up' else None
            close = (rank_up if rank_up and not rank_up_closed else
                     reward if reward is not None and not reward_closed else
                     achievement if achievement is not None and achievement_clicks < 2
                     and time.monotonic() >= achievement_retry_at else None)
            if close is not None:
                x, y, w, h = close
                self.nav.inputs.click(int(x+w/2), int(y+h/2))
                if rank_up:
                    rank_up_closed = True
                elif reward is not None:
                    reward_closed = True
                else:
                    achievement_clicks += 1
                    achievement_retry_at = time.monotonic() + 1.5
                    reward_closed = False
                deadline = time.monotonic()+15
                stable_since = previous = None
            elif observation.scene == 'live_result' and reward is None and achievement is None:
                buttons = self.next_buttons(observation)
                # Characters, rank effects and rewards keep animating after
                # Next is ready. Require the observed control itself to settle.
                panel = observation.image[630:675, 1060:1200]
                if previous is not None and float(np.mean(cv2.absdiff(previous, panel))) < 1:
                    if stable_since is None: stable_since = time.monotonic()
                else:
                    stable_since = None
                previous = panel.copy()
                if (len(buttons) == 1 and stable_since is not None and
                        time.monotonic()-stable_since >= .24):
                    return observation, buttons
            elif observation.scene not in {'holowork_get', 'live_achievement', 'live_rank_up', None, 'live_result'}:
                raise NavigationError('等待 Live 下一步時畫面已改變')
            else:
                stable_since = previous = None
            if time.monotonic() >= deadline:
                self.nav.save(observation, 'live-next-not-found')
                raise NavigationError('無法唯一確認 Live 下一步按鈕')
            self.nav.inputs.pause(.12)
            observation = self.nav.observe()

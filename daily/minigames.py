"""Fresh resource authorization for isolated minigame workers; never Live."""
from dataclasses import asdict
import time

from .navigation import FrameUnconfirmed, NavigationError
from .resources import ResourceUnavailable, read_energy_balance, read_setup_cost


def start_minigame(nav, task, status, energy, budget, before_input=lambda: None):
    scene = {'jump_rope': 'jump_setup', 'cooking': 'cooking_setup'}.get(task)
    if scene is None:
        raise NavigationError('此任務不支援小遊戲資源授權')
    if status.get('phase') != 'capture_ready':
        raise NavigationError('小遊戲模組尚未確認擷取就緒')
    for _ in range(3):
        observation = nav.observe()
        if observation.scene != scene:
            raise FrameUnconfirmed('尚未確認小遊戲開始前畫面')
        buttons = nav.text(observation, '^遊玩$', (980, 610, 260, 85))
        resource = read_energy_balance(nav, observation)
        displayed_cost = read_setup_cost(nav, observation)
        cost = energy.cost_at_setup(displayed_cost, resource)
        if cost is not None or resource != energy.resource or len(buttons) != 1:
            break
    if len(buttons) != 1 or displayed_cost is None or not resource.permits(0):
        raise FrameUnconfirmed('尚未確認小遊戲的體力、消耗量或遊玩按鈕')
    explicit_free = energy.multiplier == 0 and energy.cost == 0
    if (cost is None or cost != energy.effective_cost or not resource.permits(cost, budget)
            or (cost == 0 and resource.available != 0 and not explicit_free)):
        raise ResourceUnavailable('小遊戲實際消耗或本次資源上限不符，未開始遊玩')
    def check_fresh(*, reserved=False):
        if not 0 <= time.monotonic()-observation.captured_at <= 2:
            error = NavigationError if reserved else FrameUnconfirmed
            raise error('小遊戲開始前的資源畫面已過期')

    check_fresh()
    metadata = {'task': task, 'cost': cost, 'displayed_cost': displayed_cost,
                'nominal_cost': energy.cost, 'partial_energy_policy_verified': energy.partial_energy_play,
                'resource': asdict(resource), 'budget_remaining': budget}
    if nav.recording:
        nav.recording.mark('minigame_start_verified', **metadata)
    def authorize_input():
        check_fresh()
        before_input()
        check_fresh(reserved=True)

    x, y, w, h = buttons[0].box
    nav.inputs.click(int(x+w/2), int(y+h/2), before_post=authorize_input)
    return metadata


class MinigameResults:
    def __init__(self, navigator, task):
        self.nav = navigator
        self.scene, self.setup, self.prefix, self.label, self.summary_label = {
            'jump_rope': ('jump_result', 'jump_setup', 'jump', '跳繩', '本次跳躍次數'),
            'cooking': ('cooking_result', 'cooking_setup', 'cooking', '料理', '本次分數'),
        }[task]

    def result_page(self, *, timeout=15):
        deadline = time.monotonic()+timeout
        while True:
            observation = self.nav.observe()
            if observation.scene == self.scene:
                heading = r'^SCORE\s*ATTACK$'
                title = self.nav.text(observation, heading, (600, 130, 600, 200))
                if not title and self.prefix == 'jump':
                    title = self.nav.text(observation, heading, (755, 185, 280, 65))
                buttons = self.nav.text(observation, '下一步$', (980, 610, 260, 90))
                if len(title) == len(buttons) == 1:
                    return observation, buttons[0].box
            if time.monotonic() >= deadline:
                self.nav.save(observation, self.prefix+'-result-not-confirmed')
                raise NavigationError(self.label+'模組結束後未確認分數結果頁')
            self.nav.inputs.pause(.1)

    def finish_result(self):
        current = self.nav.observe()
        if button := self.reward_button(current):
            return self.close_reward(button)
        if button := self.event_button(current):
            return self.finish_event(current, button)
        _, button = self.result_page()
        x, y, w, h = button
        self.nav.inputs.click(int(x+w/2), int(y+h/2))
        deadline = time.monotonic()+15
        while True:
            updated = self.nav.observe()
            if button := self.reward_button(updated):
                self.nav.save(updated, self.prefix+'-rewards-confirmed')
                return self.close_reward(button)
            if button := self.event_button(updated):
                return self.finish_event(updated, button)
            if time.monotonic() >= deadline:
                self.nav.save(updated, self.prefix+'-rewards-not-confirmed')
                raise NavigationError(self.label+'獎勵頁尚未確認，未重複下一步')
            self.nav.inputs.pause(.1)

    def reward_button(self, observation):
        if observation.scene != self.scene:
            return None
        labels = self.nav.text(observation, '('+self.summary_label+'|獲得獎勵)$', (610, 220, 340, 210))
        if (self.prefix == 'cooking'
                and not any(item.text.strip().endswith(self.summary_label) for item in labels)):
            labels += self.nav.text(observation, '^本次分數$', (680, 230, 160, 50))
        if any(sum(item.text.strip().endswith(label) for item in labels) != 1
               for label in (self.summary_label, '獲得獎勵')):
            return None
        buttons = self.nav.text(observation, r'(?i)^OK\s*[!！]?$', (980, 610, 260, 90))
        if not buttons:
            buttons = self.nav.text(observation, r'(?i)^OK\s*[!！]?$', (1055, 630, 90, 35))
        return buttons[0].box if len(buttons) == 1 else None

    def close_reward(self, button):
        x, y, w, h = button
        self.nav.inputs.click(int(x+w/2), int(y+h/2))
        return self.finish_event()

    def event_button(self, observation):
        if observation.scene != self.scene:
            return None
        labels = self.nav.text(observation, '^(活動加成|已持有的活動加成指定成員|未持有活動加成指定成員|已解鎖全部劇情)$',
                               (650, 220, 550, 400))
        words = {item.text.strip() for item in labels}
        if len(words) < 2 and '活動加成' not in words:
            # The chevrons to the left can be joined to the heading by OCR.
            heading = self.nav.text(observation, '^活動加成$', (696, 266, 130, 33))
            if len(heading) == 1 and heading[0].text.strip() == '活動加成':
                words.add('活動加成')
        if len(words.intersection({'活動加成', '已持有的活動加成指定成員', '未持有活動加成指定成員', '已解鎖全部劇情'})) < 2:
            return None
        buttons = self.nav.text(observation, '下一步$', (980, 610, 260, 90))
        if not buttons:
            buttons = self.nav.text(observation, r'^下.?步$', (1057, 638, 78, 30))
        if not buttons:
            first = self.nav.text(observation, '^下$', (1056, 638, 26, 30), only_rec=True)
            last = self.nav.text(observation, '^步$', (1104, 638, 27, 30), only_rec=True)
            if len(first) == len(last) == 1:
                return 1057, 638, 78, 30
        return buttons[0].box if len(buttons) == 1 else None

    def finish_event(self, observation=None, button=None):
        deadline = time.monotonic()+45
        clicked = False
        while True:
            observation = observation or self.nav.observe()
            if observation.scene in {self.setup, 'home'}:
                return self.nav.wait_for({self.setup, 'home'}, timeout=5)
            button = button or self.event_button(observation)
            if button is not None and not clicked:
                self.nav.save(observation, self.prefix+'-event-result')
                x, y, w, h = button
                self.nav.inputs.click(int(x+w/2), int(y+h/2))
                clicked = True
            if time.monotonic() >= deadline:
                self.nav.save(observation, self.prefix+'-result-return-stalled')
                raise NavigationError(self.label+'結果尚未返回設定頁，未重複確認')
            self.nav.inputs.pause(.1)
            observation = button = None

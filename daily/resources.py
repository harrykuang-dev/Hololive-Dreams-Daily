"""Observe and configure the game's energy widget without replenishment."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import re
import cv2

from .contracts import ResourceObservation
from .navigation import FrameUnconfirmed, NavigationError, wait_for_frame
from .vision import parse_remaining


class ResourceUnavailable(NavigationError):
    pass


def parse_fraction(text):
    if not text:
        return ResourceObservation(None, None)
    # The adjacent replenishment icon can be joined to the same OCR box.
    # Accept exactly that trailing glyph; never repair or infer missing digits.
    compact = re.sub(r'\s+', '', text).replace('／', '/')
    parts = re.sub(r'[+＋]$', '', compact).split('/')
    if len(parts) != 2:
        return ResourceObservation(None, None)
    return ResourceObservation(*(parse_remaining(value) for value in parts))


def parse_consumption(text):
    match = re.fullmatch(r'\s*[×xX]\s*([0-9]+)(?:\s*[|丨｜]?\s*[×xX]\s*[0-9]+)?\s*', text or '')
    return int(match[1]) if match else None


def read_setup_cost(nav, observation, *, multiplayer=False):
    if getattr(observation, 'scene', None) in {'cooking_setup', 'jump_setup'}:
        # Stop before the separate reward multiplier. Its digits can be the
        # only text detected by a wide ROI, especially at zero energy cost.
        parts = nav.text(observation, '.*', (830, 580, 95, 45))
        if not parts:
            zero = nav.text(observation, '^0$', (840, 586, 72, 37))
            if len(zero) == 1 and zero[0].text.strip() == '0':
                return 0
        text = ''.join(item.text for item in sorted(parts, key=lambda item: item.box[0]))
        match = re.fullmatch(r'[×xX]?\s*([0-9]{1,4})', text.strip())
        return int(match[1]) if match else None
    if not multiplayer and getattr(observation, 'scene', None) == 'solo_setup':
        # This box ends before the separate gift/reward multiplier. The text
        # detector can omit the leading multiplication sign at higher costs.
        items = nav.text(observation, r'^[×xX]?\s*[0-9]{1,2}$', (840, 586, 72, 37))
        if not items:
            compact = nav.text(observation, '^[×xX]1$', (847, 586, 50, 39))
            if len(compact) == 1 and compact[0].text in ('×1', 'x1', 'X1'):
                digit = nav.text(observation, '^1$', (867, 586, 31, 38))
                if len(digit) == 1 and digit[0].text == '1':
                    return 1
        values = [match[1] for item in items if
                  (match := re.fullmatch(r'[×xX]?\s*([0-9]{1,2})', item.text.strip()))]
        if values == ['51']:
            compact = nav.text(observation, '^[×xX][0-9]{1,2}$', (845, 585, 43, 40), only_rec=True)
            digit = nav.text(observation, '^[0-9]$', (864, 586, 23, 39), only_rec=True)
            if (len(compact) == len(digit) == 1 and compact[0].text in ('×5', 'x5', 'X5')
                    and digit[0].text == '5'):
                balance = read_energy_balance(nav, observation)
                if balance.permits(5) and not balance.permits(51):
                    return 5
        return int(values[0]) if len(values) == 1 else None
    if multiplayer and getattr(observation, 'scene', None) == 'multi_ready':
        # The thin separator next to ×3 can be misread as a 1. Isolate
        # the actual cost before the separator and the reward counter.
        items = nav.text(observation, r'^[×xX]?\s*[0-9]{1,2}$', (480, 585, 60, 39), only_rec=True)
        values = [match[1] for item in items if
                  (match := re.fullmatch(r'[×xX]?\s*([0-9]{1,2})', item.text.strip()))]
        return int(values[0]) if len(values) == 1 else None
    roi = (480, 580, 180, 45) if multiplayer else (830, 580, 180, 45)
    parts = nav.text(observation, '.*', roi)
    return parse_consumption(''.join(item.text for item in sorted(parts, key=lambda item: item.box[0])))


def read_one(nav, observation, expected, roi):
    items = nav.text(observation, expected, roi)
    return items[0].text if len(items) == 1 else None


def read_energy_balance(nav, observation):
    fraction = read_one(nav, observation, '[0-9].*[/／].*[0-9]', (1025, 25, 145, 60))
    return parse_fraction(fraction)


def record_post_round_energy(nav, observation, *, task, round_number):
    recording = getattr(nav, 'recording', None)
    if recording is None or observation is None:
        return
    scenes = {'cooking': {'cooking_setup'},
              'solo_live': {'live_portal', 'song_select', 'solo_setup'}}
    balance = ResourceObservation(None, None)
    if observation.scene in scenes[task]:
        observed = read_energy_balance(nav, observation)
        if observed.permits(0):
            balance = observed
    evidence = nav.save(observation, f'{task}-zero-energy-after-round') if balance.available == 0 else None
    recording.mark('energy_balance_after_round', task=task, round=round_number,
                   scene=observation.scene, resource=asdict(balance), evidence=evidence)


@dataclass(frozen=True)
class EnergySelection:
    multiplier: int
    cost: int
    resource: ResourceObservation
    empty_energy_play: bool = False
    partial_energy_play: bool = False

    @property
    def effective_cost(self):
        if self.empty_energy_play is True and self.resource.available == 0:
            return 0
        if (self.partial_energy_play is True and type(self.cost) is int
                and type(self.resource.available) is int and 0 < self.resource.available < self.cost):
            return self.resource.available
        return self.cost

    def affordable_for(self, task):
        return (task not in {'jump_rope', 'cooking'} or self.multiplier == 0
                or (self.cost > 0 and self.resource.permits(self.cost)))

    def cost_at_setup(self, displayed_cost, resource):
        if type(displayed_cost) is not int or displayed_cost < 0 or type(self.cost) is not int:
            return None
        if self.empty_energy_play is True or self.partial_energy_play is True:
            # The policy depends on this exact balance, not a later regenerated
            # or unreadable counter. Either nominal or effective display is valid.
            if resource != self.resource or displayed_cost not in {self.cost, self.effective_cost}:
                return None
            return self.effective_cost
        return displayed_cost if displayed_cost == self.cost else None


class EnergySettings:
    def __init__(self, navigator):
        self.nav = navigator

    def read(self, observation):
        if observation.scene != 'energy_settings':
            raise NavigationError('目前不是能量設定畫面')
        low = cv2.min(cv2.min(observation.image[:, :, 0], observation.image[:, :, 1]), observation.image[:, :, 2])
        enhanced = replace(observation, image=cv2.cvtColor(low, cv2.COLOR_GRAY2BGR))
        # Two-digit values expand leftwards. The former single-digit crop
        # could turn an actual 10 into 0 and select the wrong adjustment.
        numbers = self.nav.text(enhanced, r'^[×xX]?\s*[0-9]{1,2}$', (1115, 339, 92, 65), only_rec=True)
        if not numbers:
            detected = self.nav.text(observation, r'^[×xX]?\s*[0-9]{1,2}$', (1115, 339, 92, 65))
            if len(detected) == 1 and detected[0].text.strip() == '0':
                numbers = detected
        value = (re.fullmatch(r'[×xX]?\s*([0-9]{1,2})', numbers[0].text.strip())
                 if len(numbers) == 1 else None)
        multiplier = int(value[1]) if value else None
        costs = self.nav.text(observation, '^[0-9]+$', (975, 545, 100, 70), only_rec=True)
        cost = parse_remaining(costs[0].text) if len(costs) == 1 else None
        if cost is None and multiplier == 0 and not costs:
            # The isolated large zero needs a tighter crop than multi-digit
            # costs. Accept only an actually recognized zero, never a guess.
            zero = self.nav.text(observation, '^0$', (998, 555, 50, 50), only_rec=True)
            if len(zero) == 1 and zero[0].text.strip() == '0':
                cost = 0
        fraction = read_one(self.nav, observation, '[0-9].*[/／].*[0-9]', (1025, 25, 145, 60))
        resource = parse_fraction(fraction)
        if multiplier is None or cost is None or not resource.permits(0):
            raise FrameUnconfirmed('目前畫面讀不到能量倍率、消耗量或體力')
        if multiplier == 0 and cost != 0:
            raise NavigationError('零倍率與顯示消耗量矛盾，停止調整')
        empty_energy_play = partial_energy_play = False
        if type(resource.available) is int and 0 <= resource.available < cost:
            notes = self.nav.text(observation, '.+', (820, 485, 300, 50))
            normalized = [re.sub(r'[\s，,]', '', item.text).replace('时', '時').replace('将', '將') for item in notes]
            policy = normalized.count('能量不足時將消耗目前的能量') == 1
            empty_energy_play = policy and resource.available == 0
            partial_energy_play = policy and resource.available > 0
        return EnergySelection(multiplier, cost, resource, empty_energy_play, partial_energy_play)

    def configure(self, task, multiplier, budget_remaining=None, *, required_cost=None):
        observation = self.nav.open_energy_settings(task)
        observation, selection = self.wait_read(observation)
        for _ in range(100):
            if selection.multiplier == multiplier:
                break
            anchor = 'energy_minus' if selection.multiplier > multiplier else 'energy_plus'
            button = self.nav.vision.match(observation.image, anchor)
            if button is None:
                raise NavigationError('所選倍率超出目前能量設定範圍，或調整按鈕無法辨識')
            x, y, w, h = button.box
            self.nav.inputs.click(x+w//2, y+h-2)
            observation, updated = self.wait_read(self.nav.observe(), changed_from=selection.multiplier)
            # One button press must change the setting in the requested direction.
            direction = 1 if anchor == 'energy_plus' else -1
            if (updated.multiplier-selection.multiplier)*direction <= 0:
                raise NavigationError('能量倍率變更方向異常')
            if abs(updated.multiplier-multiplier) >= abs(selection.multiplier-multiplier):
                raise NavigationError('無法精確設定所選倍率')
            selection = updated
        else:
            raise NavigationError('能量倍率調整次數已達上限')
        if not selection.affordable_for(task):
            self.nav.cancel_energy_settings()
            label = '料理' if task == 'cooking' else '跳繩'
            raise ResourceUnavailable(f'{label}需要 {selection.cost} 點，現有 {selection.resource.available} 點，未開局')
        if required_cost is not None and (selection.cost != required_cost or selection.effective_cost != required_cost):
            self.nav.cancel_energy_settings()
            raise ResourceUnavailable(f'本局須消耗 {required_cost} 點能量，畫面顯示 {selection.effective_cost}，未開局')
        if recording := getattr(self.nav, 'recording', None):
            recording.mark('energy_selection_verified', task=task, multiplier=selection.multiplier,
                           nominal_cost=selection.cost, effective_cost=selection.effective_cost,
                           resource=selection.resource.__dict__, budget_remaining=budget_remaining)
        if selection.cost < 0 or not selection.resource.permits(selection.effective_cost, budget_remaining):
            self.nav.cancel_energy_settings()
            raise ResourceUnavailable(
                f'未開始遊玩：實際消耗 {selection.effective_cost}，現有能量 {selection.resource.available}，'
                f'本次消耗上限 {budget_remaining if budget_remaining is not None else "未設定"}。'
                '消耗上限 0 僅允許零消耗；料理／跳繩可將消耗倍率設為 0。')
        if (selection.empty_energy_play or selection.partial_energy_play) and getattr(self.nav, 'recording', None) is not None:
            evidence = self.nav.save(observation, 'energy-empty-policy')
            self.nav.recording.mark('energy_empty_policy_verified', nominal_cost=selection.cost,
                                    resource=selection.resource.__dict__, evidence=evidence)
        target_scene = {'solo_live': 'solo_setup', 'cooking': 'cooking_setup', 'jump_rope': 'jump_setup'}[task]
        setup = self.nav.click_text('energy_settings', '決定$', target_scene, roi=(970, 625, 240, 75))
        attempts = 0
        def read_setup(frame):
            nonlocal attempts
            attempts += 1
            if attempts > 24:
                self.nav.save(frame, 'energy-cost-unconfirmed')
                raise NavigationError('設定後讀不到實際消耗，未開局')
            if frame.scene != target_scene:
                return None
            displayed = read_setup_cost(self.nav, frame)
            resource = (read_energy_balance(self.nav, frame)
                        if selection.empty_energy_play or selection.partial_energy_play else selection.resource)
            if displayed is not None and resource.permits(0):
                return displayed, resource

        setup, (displayed, resource) = wait_for_frame(self.nav, read_setup, observation=setup)
        if selection.cost_at_setup(displayed, resource) != selection.effective_cost:
            evidence = self.nav.save(setup, 'energy-confirmed-cost-mismatch')
            raise NavigationError(f'設定後的實際消耗量不符，未開始遊玩；{evidence}')
        return selection

    def wait_read(self, observation, *, changed_from=None):
        previous = None
        def stable(frame):
            nonlocal previous
            try:
                selection = self.read(frame) if frame.scene == 'energy_settings' else None
            except FrameUnconfirmed:
                selection = None
            # Digits animate after +/-; require two complete, identical reads.
            if selection is not None and selection.multiplier != changed_from and selection == previous:
                return selection
            previous = selection

        for _ in range(30):
            if selection := stable(observation):
                return observation, selection
            self.nav.inputs.pause(.2)
            observation = self.nav.observe()
        raise NavigationError('無法穩定確認倍率、消耗與體力，未開始遊玩')

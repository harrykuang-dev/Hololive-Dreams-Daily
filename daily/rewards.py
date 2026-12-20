"""Claim observed rewards once per page, with positive post-click confirmation."""
from __future__ import annotations

from dataclasses import dataclass
import time

import cv2
import numpy as np

from .contracts import TaskResult, TaskStatus
from .navigation import NavigationError


@dataclass(frozen=True)
class RewardView:
    observation: object
    page: str | None
    state: str
    button: tuple | None = None


def claim_button_state(image, box):
    """Measure a coherent button fill next to an OCR-confirmed label."""
    x, y, w, h = map(int, box)
    patch = image[max(0, y-4):min(720, y+h+4), max(0, x-15):min(1280, x+w+15)]
    if not patch.size:
        return 'unknown'
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    mask = hsv[:, :, 1] >= 65
    if mask.sum() < max(150, mask.size * .28):
        return 'unknown'
    pixels = hsv[mask]
    hue = np.bincount(pixels[:, 0], minlength=180).argmax()
    distance = abs(pixels[:, 0].astype(int) - hue)
    fill = pixels[np.minimum(distance, 180-distance) <= 10, 2]
    if fill.size < .75 * len(pixels):
        return 'unknown'
    value = float(np.median(fill))
    return 'claimable' if value >= 245 else 'empty' if value <= 230 else 'unknown'


MISSION_TABS = {'每日': ('daily', 260), '每週': ('weekly', 340), '賽季': ('season', 430)}


def mission_tab(image, tabs):
    visible = set()
    for tab in tabs:
        label = tab.text.strip().replace('赛', '賽')
        if label not in MISSION_TABS:
            return None
        page, expected_y = MISSION_TABS[label]
        x, y, w, h = tab.box
        if page in visible or abs(x+w/2-192) > 23 or abs(y+h/2-expected_y) > 15:
            return None
        visible.add(page)
    if len(visible) < 2:
        return None
    selected = []
    for page, y in MISSION_TABS.values():
        edges = [image[y-6:y+6, x:x+18] for x in (111, 249)]
        levels = [np.median(patch.min(axis=2)) for patch in edges]
        if min(levels) >= 205:
            selected.append(page)
        elif max(levels) > 150:
            return None
    if len(selected) == 1 and visible | set(selected) == {page for page, _ in MISSION_TABS.values()}:
        return selected[0]
    return None


class RewardsRunner:
    def __init__(self, navigator, progress=lambda result: None):
        self.nav, self.progress = navigator, progress
        self.claimed = 0

    def read(self, observation=None):
        observation = observation or self.nav.observe()
        scene = observation.scene
        page = None
        if scene == 'holowork_get':
            return RewardView(observation, None, 'get')
        if scene == 'daily_missions':
            tabs = self.nav.text(observation, r'^(每日|每週|[賽赛]季)$', (90, 230, 200, 240))
            page = mission_tab(observation.image, tabs)
            if page is None and not tabs:
                labels = {item.text.strip() for item in self.nav.text(
                    observation, r'^(免費|豪華)$', (85, 290, 150, 260))}
                if labels == {'免費', '豪華'}:
                    page = 'pass'
        elif scene == 'event_missions':
            selected = []
            for name, x in (('event_daily', 430), ('event_free', 850)):
                underline = observation.image[170:177, x:x+320]
                hsv = cv2.cvtColor(underline, cv2.COLOR_BGR2HSV)
                if np.mean((hsv[:, :, 1] >= 65) & (hsv[:, :, 2] >= 170)) >= .25:
                    selected.append(name)
            if len(selected) == 1:
                page = selected[0]
        elif scene in ('achievements', 'gifts'):
            page = scene
        if page is None:
            return RewardView(observation, None, 'unknown')
        if page == 'gifts' and self.nav.text(observation, '^沒有可領取的物品$', (400, 350, 540, 180)):
            return RewardView(observation, page, 'empty')
        # The recorded dimmed achievement label reads 健领取 in PP-OCRv5;
        # keep this variant confined to its fixed bottom-right claim control.
        expected = r'^一?[鍵键健](?:[領领])?取$' if page == 'achievements' else r'^全部[領领]取$'
        items = self.nav.text(observation, expected, (1000, 610, 230, 75))
        if not items and page == 'achievements':
            items = self.nav.text(observation, expected, (1055, 615, 120, 45), only_rec=True)
        if len(items) != 1:
            if not items and page in ('event_daily', 'event_free'):
                statuses = self.nav.text(observation, r'^(達成|[→➜]?\s*GO|[√✔]?\s*[領领]取)$', (1030, 210, 200, 370))
                if statuses and not any('取' in item.text for item in statuses):
                    return RewardView(observation, page, 'empty')
            return RewardView(observation, page, 'unknown')
        button = tuple(items[0].box)
        state = claim_button_state(observation.image, button)
        return RewardView(observation, page, state, button)

    def stable(self, page, *, states=('claimable', 'empty')):
        previous, since = None, None
        deadline = time.monotonic()+25
        while True:
            view = self.read()
            key = (view.page, view.state)
            if view.page == page and view.state in states:
                if previous != key:
                    previous, since = key, time.monotonic()
                elif time.monotonic()-since >= .5:
                    return view
            else:
                previous, since = None, None
            if time.monotonic() >= deadline:
                self.nav.save(view.observation, page+'-not-confirmed')
                raise NavigationError(f'無法確認 {page} 頁籤或領取狀態，未點擊領取')
            self.nav.inputs.pause(.15)

    def collect(self, page):
        view = self.stable(page)
        if view.state == 'empty':
            self.nav.save(view.observation, page+'-nothing-to-claim')
            return
        self.progress(TaskResult(TaskStatus.RUNNING, f'領取 {page} 可用獎勵',
                                 self.claimed, pending_round=True))
        self.nav.save(view.observation, page+'-before-claim')
        x, y, w, h = view.button
        self.nav.inputs.click(int(x+w/2), int(y+h/2))  # Never retry a claim.
        deadline = time.monotonic()+25
        close_count, next_close = 0, 0
        empty_since = None
        while True:
            view = self.read()
            if view.state == 'get' and close_count < 3 and time.monotonic() >= next_close:
                close = self.nav.received_reward_button(view.observation)
                if close:
                    if not close_count:
                        self.nav.save(view.observation, page+'-received')
                    x, y, w, h = close
                    self.nav.inputs.click(int(x+w/2), int(y+h/2))
                    close_count += 1
                    next_close = time.monotonic()+2
            now = time.monotonic()
            if view.page != page or view.state != 'empty':
                empty_since = None
            elif empty_since is None:
                empty_since = now
            elif now-empty_since >= .5:
                self.claimed += 1
                evidence = self.nav.save(view.observation, page+'-claimed')
                self.progress(TaskResult(TaskStatus.RUNNING, f'已確認 {page} 領取完成',
                                         self.claimed, evidence))
                return
            if now >= deadline:
                self.nav.save(view.observation, page+'-claim-unconfirmed')
                raise NavigationError(f'{page} 領取尚未確認，未再次點擊')
            self.nav.inputs.pause(.15)

    def select_missions(self, page):
        observation = self.nav.wait_for({'daily_missions'}, timeout=5)
        if self.read(observation).page == 'pass':
            self.nav.click_text('daily_missions', '^任務$', 'daily_missions', roi=(340, 125, 150, 65))
        label = {'daily': '每日', 'weekly': '每週', 'season': '[賽赛]季'}[page]
        observation = self.nav.wait_for({'daily_missions'}, timeout=5)
        if self.read(observation).page != page:
            self.nav.click_text('daily_missions', '^'+label+'$', 'daily_missions',
                                roi=(90, 230, 200, 240), offset_x=50)
        self.stable(page)

    def run(self, *, missions_and_gifts_only=False):
        if not missions_and_gifts_only and self.read().page == 'pass':
            self.collect('pass')
        for page in ('daily', 'weekly', 'season'):
            self.select_missions(page)
            self.collect(page)
        if not missions_and_gifts_only:
            self.nav.click_text('daily_missions', '^通行證$', 'daily_missions', roi=(100, 125, 150, 65))
            self.collect('pass')  # Mission points can unlock another pass reward.
            self.nav.to_home()
            self.nav.click_text('home', '^成就$', 'achievements', roi=(800, 10, 380, 110))
            self.collect('achievements')
        self.nav.to_home()
        self.nav.inputs.click(1213, 55)
        self.nav.wait_for({'main_menu'})
        self.nav.click_text('main_menu', '^禮物$', 'gifts', roi=(20, 170, 170, 300))
        self.collect('gifts')
        evidence = self.nav.save(self.nav.to_home(), 'rewards-returned-home')
        reason = ('已檢查任務獎勵與選單禮物箱' if missions_and_gifts_only
                  else '已檢查任務、通行證、成就及禮物箱獎勵')
        return TaskResult(TaskStatus.COMPLETE, reason, self.claimed, evidence)

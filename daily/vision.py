from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import time

import cv2
import numpy as np

from .contracts import AutoObservation


@dataclass(frozen=True)
class Match:
    name: str
    score: float
    box: tuple[int, int, int, int]


THEMED = frozenset({
    'home', 'home_games_button', 'home_games_dxgi', 'live_portal', 'multi_portal', 'live_result',
    'solo_setup', 'multi_ready', 'solo_auto_on', 'multi_auto_on', 'portal_en', 'portal_go', 'portal_go_en',
    'minigame_portal', 'jump_result', 'cooking_result', 'fishing_map_second', 'fishing_setup_second',
    'notifications', 'park_interact_key', 'park_dialogue_next', 'notification_header_en', 'daily_missions',
    'event_missions', 'event_list', 'gifts', 'achievements', 'holowork', 'holowork_get', 'map_card_close',
    'high_low_close', 'energy_minus', 'energy_plus',
})


def template_scores(search, template, name):
    scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
    if name not in THEMED:
        return scores

    def shape(image):
        b, g, r = cv2.split(image)
        return cv2.min(cv2.min(b, g), r)

    pattern = shape(template)
    if cv2.meanStdDev(pattern)[1].item() <= 12:
        return scores
    layer = shape(search)
    contours = cv2.matchTemplate(layer, pattern, cv2.TM_CCOEFF_NORMED)
    if name in {'notifications', 'notification_header_en'}:
        header = cv2.matchTemplate(cv2.subtract(layer, 160), cv2.subtract(pattern, 160), cv2.TM_CCOEFF_NORMED)
        contours = np.maximum(contours, header)
    return np.maximum(scores, contours)


TOOLBAR_AREAS = {'遊戲': (13, 13, 32, 26), 'Live': (90, 9, 35, 44), '任務': (160, 10, 24, 40)}


def toolbar_pattern(template, area):
    x, y, w, h = area
    icon = template[y:y+h, x:x+w]
    light = icon.min(axis=2) > 218
    ink = (icon.min(axis=2) < 90) & (icon.max(axis=2) < 170)
    return icon.min(axis=2), light, ink


DIFFICULTY_CENTERS = (741, 818, 895, 972)


def selected_difficulty(frame, *, solo=False):
    if getattr(frame, "shape", None) != (720, 1280, 3):
        return None
    left, top = (630, 590) if solo else (696, 605)
    centers = (675, 763, 850, 938) if solo else DIFFICULTY_CENTERS
    strip = frame[top:top+66, left:centers[-1]+47]
    mask = cv2.inRange(strip, (220,)*3, (255,)*3)
    boxes = cv2.connectedComponentsWithStats(mask)[2][1:]
    slots = [index for x, y, width, height, area in boxes
             if 64 <= width <= 84 and 43 <= height <= 56 and 2050 <= area <= 3650
             and abs(y + height/2 - 35) <= 5
             for index, center in enumerate(centers)
             if abs(x + width/2 + left - center) <= 6]
    return slots[0] if len(slots) == 1 else None


class Vision:
    def __init__(self, resources: Path):
        self.resources = resources
        self.anchors = json.loads((resources / 'anchors.json').read_text(encoding='utf-8'))
        self.images = {name: cv2.imread(str(resources / 'image' / record['file']))
                       for name, record in self.anchors.items()}
        if any(image is None for image in self.images.values()):
            raise FileNotFoundError('Missing UI anchor')
        self.toolbar = {name: toolbar_pattern(self.images['home'], area)
                        for name, area in TOOLBAR_AREAS.items()} if 'home' in self.images else {}

    @staticmethod
    def normalize(image):
        if image is None or image.size == 0:
            raise ValueError('Empty game frame')
        h, w = image.shape[:2]
        if abs(w / h - 16 / 9) > 0.04:
            raise ValueError('Game client must use 16:9 content')
        if (h, w) == (720, 1280):
            return image
        return cv2.resize(image, (1280, 720), interpolation=cv2.INTER_AREA)

    def match(self, frame, name: str) -> Match | None:
        entry = self.anchors[name]
        x, y, w, h = entry['roi']
        horizontal = {'solo_boost_button': 16, 'solo_auto_on': 26}.get(name, 8)
        x0, y0 = max(0, x-horizontal), max(0, y-8)
        right = 54 if name == 'solo_auto_on' else horizontal
        search = frame[y0:min(720, y+h+8), x0:min(1280, x+w+right)]
        template = self.images[name]
        scores = template_scores(search, template, name)
        _, score, _, location = cv2.minMaxLoc(scores)
        if (name == 'solo_setup' and .85 <= score < entry['threshold']
                and 'solo_boost_button' in self.images and self.match(frame, 'solo_boost_button')):
            layer = cv2.GaussianBlur(search.min(2), (5, 5), 0)
            pattern = cv2.GaussianBlur(template.min(2), (5, 5), 0)
            _, shape_score, _, position = cv2.minMaxLoc(cv2.matchTemplate(layer, pattern, cv2.TM_CCOEFF_NORMED))
            if shape_score >= .94 and max(abs(a - b) for a, b in zip(position, location)) <= 2:
                score, location = shape_score, position
        if name == 'solo_boost_button' and .72 <= score < entry['threshold']:
            left, top = location
            candidate = search[top:top+h, left:left+w]
            mask = np.full((h, w), 255, np.uint8)
            mask[12:44, 12:46] = 0
            score = float(cv2.matchTemplate(candidate, template, cv2.TM_CCOEFF_NORMED, mask=mask)[0, 0])
        if name == 'home_games_button' and score < entry['threshold'] and 'home_games_dxgi' in self.images:
            return self.match(frame, 'home_games_dxgi')
        if name in {'solo_auto_on', 'multi_auto_on'}:
            left, top = location
            switch = search[top:top+h, left:left+w]
            knob = switch[12:29, 48:65]
            track = switch[9:32, 10:32]
            if not np.isfinite(score) or np.mean(knob.min(2) > 218) < .90:
                return None
            saturated = np.mean((track.max(2) - track.min(2)) > 55) >= .55
            if not saturated or score < entry['threshold']:
                if name != 'solo_auto_on' or score < .88:
                    return None
                color = np.median(track, axis=(0, 1))
                leader = np.median(frame[500:510, 170:180], axis=(0, 1))
                if color.max() < 32 or np.max(np.abs(color-leader)) > 12:
                    return None
                mask = np.ones((h, w), np.uint8)
                mask[6:35, 6:35] = 0
                score = float(cv2.matchTemplate(switch.min(2), template.min(2),
                                                cv2.TM_CCOEFF_NORMED, mask=mask)[0, 0])
                if score < .95:
                    return None
        if not np.isfinite(score) or score < entry['threshold']:
            return None
        return Match(name, score, (x0+location[0], y0+location[1], w, h))

    def toolbar_icons(self, frame):
        icons = {}
        for label, (pattern, light, ink) in self.toolbar.items():
            x, y, w, h = TOOLBAR_AREAS[label]
            x += self.anchors['home']['roi'][0]
            y += self.anchors['home']['roi'][1]
            region = frame[y-2:y+h+2, x-2:x+w+2].min(axis=2)
            if region.shape != (h+4, w+4) or not light.any() or not ink.any():
                continue
            scores = cv2.matchTemplate(region, pattern, cv2.TM_CCOEFF_NORMED,
                                       mask=(light | ink).astype(np.uint8))
            _, score, _, (dx, dy) = cv2.minMaxLoc(np.where(np.isfinite(scores), scores, -1))
            if score < .91:
                continue
            icon = region[dy:dy+h, dx:dx+w]
            white = icon[light].mean()
            if white > 220 and white - icon[ink].mean() > 24:
                icons[label] = (x+dx-2, y+dy-2, w, h)
        return icons

    def scene(self, frame) -> str | None:
        if (selected_difficulty(frame) is not None and 'multi_ready' in self.images
                and 'multi_auto_on' in self.images and self.match(frame, 'multi_auto_on')):
            heading = self.images['multi_ready'][:, 35:150].min(axis=2)
            scores = cv2.matchTemplate(frame[4:65, 610:750].min(axis=2), heading, cv2.TM_CCOEFF_NORMED)
            if cv2.minMaxLoc(scores)[1] >= .68:
                return 'multi_ready'
        candidates = [match for name in self.anchors if self.anchors[name].get('scene', True)
                      and '_auto_on' not in name
                      and (match := self.match(frame, name))]
        if not candidates:
            if 'portal_en' in self.images and self.match(frame, 'portal_en'):
                return 'minigame_portal'
            if len(self.toolbar_icons(frame)) >= 2:
                return 'home'
            return None
        highest_priority = max(self.anchors[match.name].get('priority', 0) for match in candidates)
        candidates = [match for match in candidates
                      if self.anchors[match.name].get('priority', 0) == highest_priority]
        candidates.sort(key=lambda value: value.score, reverse=True)
        if len(candidates) > 1 and candidates[0].score - candidates[1].score < .025:
            return None
        return candidates[0].name

    def find_all(self, frame, name: str, *, roi=None) -> list[Match]:
        x, y, w, h = roi or (0, 0, 1280, 720)
        template = self.images[name]
        th, tw = template.shape[:2]
        scores = template_scores(frame[y:y+h, x:x+w], template, name)
        results = []
        while len(results) < 12:
            _, score, _, location = cv2.minMaxLoc(scores)
            if not np.isfinite(score) or score < self.anchors[name]['threshold']:
                break
            px, py = location
            results.append(Match(name, score, (x+px, y+py, tw, th)))
            scores[max(0,py-th):py+th, max(0,px-tw):px+tw] = -1
        if not results and name == 'portal_go' and 'portal_go_en' in self.images:
            return self.find_all(frame, 'portal_go_en', roi=roi)
        return sorted(results, key=lambda result: (result.box[0], result.box[1]))

    def auto(self, frame, scene: str, remaining_text: str | None,
             captured_at: float | None = None) -> AutoObservation:
        anchor = {'solo_setup': 'solo_auto_on', 'multi_ready': 'multi_auto_on'}.get(scene)
        enabled = bool(anchor and self.match(frame, anchor))
        remaining = parse_remaining(remaining_text)
        return AutoObservation(enabled, remaining, scene,
                               time.monotonic() if captured_at is None else captured_at)


def parse_remaining(text: str | None) -> int | None:
    if not text:
        return None
    match = re.fullmatch(r'\s*(?:還有\s*)?([0-9]+(?:\.[0-9]+)?)\s*([kKmM萬]?)\s*(?:次)?\s*', text)
    if not match:
        return None
    factor = {'': 1, 'k': 1000, 'm': 1000000, '萬': 10000}[match[2].lower()]
    value = float(match[1]) * factor
    return int(value) if value.is_integer() and value >= 0 else None

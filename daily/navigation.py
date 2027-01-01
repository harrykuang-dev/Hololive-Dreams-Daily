"""Observed scene transitions. Consuming actions are separated from navigation."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import math
import re
import time

import cv2
import numpy as np

from .inputs import CursorInterrupted, Inputs
from .vision import Match, Vision, selected_difficulty, template_scores
from .window_capture import game_in_foreground, game_pid, recover_foreground


class NavigationError(RuntimeError):
    pass


class FrameUnconfirmed(NavigationError):
    """The current frame cannot authorize the next action."""


def wait_for_frame(navigator, examine, *, observation=None, capture=None):
    """Read new frames until a condition is confirmed or the task is cancelled."""
    while True:
        if observation is None:
            observation = navigator.observe() if capture is None else capture()
        try:
            result = examine(observation)
        except FrameUnconfirmed:
            result = None
        if result is not None:
            return observation, result
        navigator.inputs.pause(.09)
        observation = None


class EntryUnavailable(NavigationError):
    pass


class SessionDisplaced(RuntimeError):
    def __init__(self, evidence: str, observation=None):
        self.observation = observation
        super().__init__('遊戲帳號已在其他裝置登入，本輪已停止')
        self.evidence = evidence


@dataclass(frozen=True)
class Observation:
    image: object
    scene: str | None
    captured_at: float


def known_gift_line(signature):
    return re.sub(r'[\s|，,！!。.～~]+', '', signature) in {
        '這是我的一點小心意收下吧', '來請收下希望這能對你有幫助'}


class Navigator:
    def __init__(self, context, resources: Path, evidence: Path, *, recording=None):
        self.context = context
        self.controller = context.tasker.controller
        self.recording = recording
        self._focus_epoch = 0
        self._restores = 0
        self._last_capture = None
        self._resume_image = None
        self._game_pid = None
        self._placement = None
        options = {'guard': self._check_game, 'trace': recording.mark} if recording else {}
        self.inputs = Inputs(self.controller, stopping=lambda: context.tasker.stopping, **options)
        self.vision = Vision(resources)
        self.evidence = evidence
        self._last_known_scene = None
        self._unknown_recovery_used = False
        evidence.mkdir(parents=True, exist_ok=True)

    def bind_focus(self, placement):
        self._game_pid = game_pid(self.recording.hwnd)
        self._placement = placement
        self.inputs.validate = self._validate_resume

    def _check_game(self):
        status = self.recording.check() or {}
        hwnd = getattr(self.recording, 'hwnd', None)
        if hwnd is None:
            return
        if (game_in_foreground(hwnd) and not status.get('focus_paused')
                and status.get('focus_epoch', 0) == self._focus_epoch):
            return
        if self._game_pid is None:
            raise NavigationError('遊戲視窗已離開前景，停止操作')
        held = set(self.inputs.held)
        self.inputs.release_all()
        self.recording.mark('foreground_lost')
        self._focus_epoch = recover_foreground(self.recording, self._game_pid,
                                               self.inputs.stopping, self._placement)
        self._restores += 1
        self._resume_image = self._last_capture
        self.recording.mark('foreground_restored', epoch=self._focus_epoch)
        if held == {Inputs.RIGHT_ALT} and self._resume_image is not None:
            raise CursorInterrupted('恢復前景後須重新確認游標位置')
        if held:
            raise NavigationError('失焦時按鍵已釋放，中止未完成的輸入')

    def _validate_resume(self, x=None, y=None):
        previous = self._resume_image
        if previous is None:
            return
        current = self.capture_frame().image
        old = self.vision.normalize(previous)
        if x is None or not self.vision.scene(old) or self.vision.scene(old) != self.vision.scene(current):
            raise NavigationError('恢復前景後畫面未確認，取消原操作')
        roi = (slice(max(0, y-32), y+32), slice(max(0, x-64), x+64))
        if cv2.norm(old[roi], current[roi], cv2.NORM_L1) / old[roi].size > 8:
            raise NavigationError('恢復前景後按鈕已變更，取消原操作')
        self.inputs.check()
        if self._resume_image is not None:
            raise NavigationError('畫面再次失焦')

    def _screencap(self):
        while True:
            self.inputs.check()
            generation = getattr(self, '_restores', 0)
            try:
                frame = self._read_frame()
            except (RuntimeError, TimeoutError):
                self.inputs.check()
                if generation == getattr(self, '_restores', 0):
                    raise
                continue
            if generation == getattr(self, '_restores', 0):
                self._last_capture = frame[0]
                self._resume_image = None
                return frame

    def _read_frame(self):
        if getattr(self, 'frames', None) is not None:
            try:
                frame = self.frames.read(fresh=True, stopping=lambda: self.context.tasker.stopping)
            except InterruptedError:
                self.inputs.check()
                raise
            self.inputs.check()
            return frame
        job = self.controller.post_screencap().wait()
        if not job.succeeded:
            raise NavigationError('無法擷取遊戲畫面')
        captured = time.monotonic()
        self.inputs.check()
        return job.get(), captured

    def capture_frame(self) -> Observation:
        """Capture for a caller that verifies its own screen controls."""
        image, captured = self._screencap()
        observation = Observation(self.vision.normalize(image), None, captured)
        if self.session_displaced_notice(observation):
            raise SessionDisplaced(self.save(observation, 'session-displaced'))
        return observation

    def observe(self, *, park_loading_only=False, multiplayer=False) -> Observation:
        if multiplayer:
            frame = self.capture_frame()
            scene = self.vision.scene(frame.image)
            if scene in (None, 'song_select') and self.multiplayer_ready_controls(frame):
                scene = 'multi_ready'
            observation = Observation(frame.image, scene, frame.captured_at)
        else:
            image, captured = self._screencap()
            observation = self.interpret(image, captured_at=captured, park_loading_only=park_loading_only)
        if self.recording:
            self.recording.mark('observation', scene=observation.scene)
        if observation.scene == 'session_displaced':
            raise SessionDisplaced(self.save(observation, 'session-displaced'), observation)
        if observation.scene is not None:
            self._last_known_scene = observation.scene
        return observation

    def other_menu_visible(self, observation):
        items = self.text(observation, r'^(標題畫面|[結结]束遊戲|客服諮詢)$', (150, 250, 950, 220))
        words = {item.text.strip().replace('结', '結') for item in items}
        return {'標題畫面', '結束遊戲', '客服諮詢'} <= words

    def live_unit_visible(self, observation):
        frame = observation.image
        if (cv2.countNonZero(cv2.inRange(frame[106:160, 1018:1228], (225, 225, 225), (255, 255, 255))) < 3500
                or cv2.countNonZero(cv2.inRange(frame[46:81, 97:191], (225, 225, 225), (255, 255, 255))) < 250):
            return False
        title = self.text(observation, '^Unit$', (0, 0, 311, 112))
        return (any(item.text.strip() == 'Unit' for item in title)
                and bool(self.text(observation, '推薦編組', (1010, 83, 239, 96))
                         or self.text(observation, '隊長', (121, 497, 46, 25), only_rec=True)))

    def interpret(self, image, *, captured_at=None, park_loading_only=False):
        captured = time.monotonic() if captured_at is None else captured_at
        frame = self.vision.normalize(image)
        if self.park_teleport_loading(frame):
            return Observation(frame, 'park_teleport_loading', captured)
        if park_loading_only:
            return Observation(frame, None, captured)
        scene = self.vision.scene(frame)
        observation = Observation(frame, scene, captured)
        if scene in (None, 'solo_setup') and self.live_unit_visible(observation):
            return Observation(frame, 'live_unit', captured)
        recent_menu = getattr(self, '_last_known_scene', None) in {'main_menu', 'other_menu'}
        if scene is None and recent_menu and self.other_menu_visible(observation):
            return Observation(frame, 'other_menu', captured)
        if scene == 'song_select' and self.multiplayer_ready_controls(observation):
            # Both pages share song artwork. Ready's fixed controls take
            # precedence over the selection template's changing background.
            return Observation(frame, 'multi_ready', captured)
        if scene == 'fishing_map_second':
            # MAP's large shared header cannot distinguish the three areas.
            area = self.text(observation, '汽水泡泡灣', (65, 5, 350, 110))
            if not any('汽水泡泡灣' in getattr(item, 'text', '') for item in area):
                scene = 'park_map'
        if scene in (None, 'home') and self.vision.match(frame, 'notification_header_en'):
            return Observation(frame, 'notifications', captured)
        if scene in (None, 'home') and (self.vision.match(frame, 'park_dialogue_next')
                                      or self.park_dialogue_footer(observation)):
            return Observation(frame, 'park_dialogue', captured)
        if scene is None:
            # The park backdrop and notification badges can obscure labels.
            # The gamepad icon can stand in for its own unreadable label.
            toolbar = self.text(observation, r'^(遊戲|Live|任務|成就|Game|Mission|Achievs|Gacha)$', (700, 15, 480, 100))
            labels = {getattr(item, 'text', '').strip() for item in toolbar}
            words = labels & {'遊戲', 'Live', '任務', '成就'}
            english = labels & {'Game', 'Live', 'Mission', 'Achievs', 'Gacha'}
            if len(words) >= 3 or (len(english) >= 3 and self.vision.match(frame, 'home_games_button')):
                scene = 'home'
            elif (len(words) == 2 and '遊戲' not in words
                    and self.vision.match(frame, 'home_games_button')):
                scene = 'home'
            else:
                if self.session_displaced_notice(observation):
                    return Observation(frame, 'session_displaced', captured)
                if self.game_update_button(observation):
                    return Observation(frame, 'game_update', captured)
                menu = self.text(observation, r'^(個人檔案|會員資格|持有物|其他)$', (680, 110, 530, 440))
                menu_words = {getattr(item, 'text', '').strip() for item in menu}
                if len(menu_words.intersection({'個人檔案', '會員資格', '持有物', '其他'})) >= 3:
                    return Observation(frame, 'main_menu', captured)
                heading = self.text(observation, r'^MAP$', (65, 5, 240, 95))
                if any(getattr(item, 'text', '').strip() == 'MAP' for item in heading):
                    area = self.text(observation, '汽水泡泡灣', (65, 5, 350, 110))
                    scene = 'fishing_map_second' if any('汽水泡泡灣' in getattr(item, 'text', '')
                                                       for item in area) else 'park_map'
                    return Observation(frame, scene, captured)
                if replay := self.replay_exit(observation):
                    return Observation(frame, replay[0], captured)
                if self.raft_setup_controls(observation):
                    return Observation(frame, 'raft_setup', captured)
                if self.fishing_failure_controls(observation):
                    return Observation(frame, 'fishing_failure', captured)
                if self.multiplayer_ready_controls(observation):
                    return Observation(frame, 'multi_ready', captured)
                if self.song_select_controls(observation):
                    return Observation(frame, 'song_select', captured)
                if self.event_home_controls(observation):
                    return Observation(frame, 'event_home', captured)
                if self.expired_conversion_button(observation):
                    return Observation(frame, 'expired_conversion', captured)
                if self.file_update_button(observation):
                    return Observation(frame, 'file_update', captured)
                if self.date_change_button(observation):
                    return Observation(frame, 'date_changed', captured)
                if self.standard_login_bonus_button(observation):
                    return Observation(frame, 'login_bonus_standard', captured)
                if self.login_reward_button(observation):
                    return Observation(frame, 'login_reward', captured)
                if self.live_rank_up_button(observation):
                    return Observation(frame, 'live_rank_up', captured)
                if self.live_achievement_button(observation):
                    return Observation(frame, 'live_achievement', captured)
                if self.game_title_button(observation):
                    return Observation(frame, 'game_title', captured)
                if self.game_title_ready_button(observation):
                    return Observation(frame, 'game_title_ready', captured)
                if self.game_title_loading(observation):
                    return Observation(frame, 'game_title_loading', captured)
                # GET overlays inherit the underlying page's colour. Require
                # both labels instead of matching a blue header on a red page.
                if self.received_reward_button(observation):
                    return Observation(frame, 'holowork_get', captured)
                work = [item for item in self.text(observation, r'^[Hh]olo[Ww]ork$', (90, 0, 270, 95))
                        if re.fullmatch(r'[Hh]olo[Ww]ork', getattr(item, 'text', '').strip())]
                if not work and any(re.fullmatch(r'查看行程表[！!]', item.text.strip())
                                    for item in self.text(observation, r'^查看行程表[！!]$',
                                                          (90, 10, 170, 34))):
                    # Keep the cursor and the adjacent ? badge out of the title
                    # crop. Detected OCR can join their contours to "holowork".
                    work = [item for item in self.text(observation, r'(?i)^holowork$', (102, 49, 173, 39),
                                                       only_rec=True)
                            if item.text.strip().casefold() == 'holowork']
                if len(work) == 1:
                    scene = 'holowork'
                elif not work and not recent_menu and self.other_menu_visible(observation):
                    scene = 'other_menu'
        return Observation(frame, scene, captured)

    def session_displaced_notice(self, observation):
        expected = r'^已[於于]其他[裝装]置登入[，,]?即[將将]返回[標标][題题][畫画]面[。]?$'
        labels = self.text(observation, '.+', (390, 333, 500, 58))
        line = ''.join(item.text for item in sorted(labels, key=lambda item: item.box[0]))
        return bool(re.fullmatch(expected, re.sub(r'\s+', '', line)))

    def displaced_button(self, observation):
        if not self.session_displaced_notice(observation):
            return None
        for roi in ((980, 605, 255, 105), (1070, 630, 105, 55)):
            buttons = self.text(observation, '^OK$', roi)
            if buttons:
                return tuple(buttons[0].box) if len(buttons) == 1 and buttons[0].text.strip() == 'OK' else None
        return None

    def song_select_controls(self, observation):
        # The selected difficulty and the rating can change the old template.
        controls = (('搜尋', (648, 31, 111, 49)), ('譜面資訊', (979, 529, 116, 33)),
                    ('決定', (1060, 575, 185, 110)))
        for name, roi in controls:
            labels = self.text(observation, f'^{name}$', roi)
            if len(labels) != 1 or labels[0].text.strip() != name:
                return False
        return True

    @staticmethod
    def park_teleport_loading(frame):
        field = frame[160:580:4, 135:415:4]
        mean, deviation = cv2.meanStdDev(field)
        if deviation.max() < 12:
            def striped(y):
                line = cv2.inRange(frame[y:y+1, 50:1230], (225,)*3, (255,)*3)[0]
                changes = (line[1:] != line[:-1]).nonzero()[0]
                return (48 <= len(changes) <= 64 and
                        ((changes[2:] - changes[:-2] >= 39) &
                         (changes[2:] - changes[:-2] <= 47)).mean() > .85)

            if striped(50) and striped(669):
                def white_ratio(patch):
                    mask = cv2.inRange(patch, (225,)*3, (255,)*3)
                    return cv2.countNonZero(mask) / mask.size

                if (.06 < white_ratio(frame[160:452, 520:780]) < .45
                        and .06 < white_ratio(frame[475:545, 540:740]) < .42):
                    return True
        if deviation.max() < 9 and mean.max() - mean.min() >= 30:
            logo = frame[160:452, 545:970]
            white = cv2.inRange(logo, (235, 235, 235), (255, 255, 255))
            chevron = cv2.inRange(frame[:, 900:1270], (145, 170, 205), (220, 232, 255))
            if (.08 <= cv2.countNonZero(white) / white.size <= .20
                    and cv2.countNonZero(chevron) >= chevron.size * .36):
                return True
        # The door animation can cover the centre and the upper band can be
        # entirely pale. Both borders keep the same blue and pale palette.
        blue_pixels = 0
        for band in (frame[15:75, 40:1240], frame[645:705, 40:1240]):
            blue = cv2.inRange(band, (235, 140, 24), (255, 204, 61))
            pale = cv2.inRange(band, (236, 229, 157), (255, 255, 255))
            if cv2.countNonZero(cv2.bitwise_or(blue, pale)) < blue.size * .88:
                return False
            blue_pixels += cv2.countNonZero(blue)
        return blue_pixels >= blue.size * .48

    def multiplayer_ready_controls(self, observation):
        heading = r'^(?:∴\s*)?難易度選擇中$'
        labels = [getattr(item, 'text', '').strip() for item in
                  self.text(observation, heading, (540, 5, 240, 55))]
        if sum(bool(re.fullmatch(heading, label)) for label in labels) != 1:
            return False
        auto = [item for item in self.text(observation, '^AUTO$', (125, 625, 90, 55))
                if getattr(item, 'text', '').strip() == 'AUTO']
        if len(auto) != 1:
            return False
        difficulty = self.text(observation, r'EASY|NORMAL|HARD|EXPERT', (700, 650, 325, 50))
        words = re.findall(r'\b(?:EASY|NORMAL|HARD|EXPERT)\b',
                           ' '.join(getattr(item, 'text', '') for item in difficulty))
        # EXPERT can fall below the OCR threshold. Require all other fixed
        # labels, without interpreting the Auto label as an enabled switch.
        return all(words.count(word) == 1 for word in ('EASY', 'NORMAL', 'HARD'))

    def fishing_failure_controls(self, observation):
        # A failed catch has a different heading from the success template.
        # Only recognize its fixed labels; never click Continue to recover it.
        groups = [
            (r'^失敗$', (870, 150, 220, 100)),
            (r'^魚[餌饵]被吃掉了[.…⋯]*$', (790, 245, 350, 70)),
            (r'^[×xX✕]?\s*取消$', (720, 620, 230, 80)),
            (r'^繼續$', (1000, 620, 200, 80)),
        ]
        for expected, roi in groups:
            labels = [item for item in self.text(observation, expected, roi)
                      if re.fullmatch(expected, getattr(item, 'text', '').strip())]
            if len(labels) != 1:
                return False
        return True

    def save(self, observation: Observation, name: str) -> str:
        path = self.evidence / f'{name}-{time.time_ns()}.png'
        if not cv2.imwrite(str(path), observation.image):
            raise OSError('Cannot save scene evidence')
        if self.recording:
            self.recording.mark('evidence', scene=observation.scene, path=str(path))
        return str(path)

    def wait_for(self, scenes, *, timeout=None, stable_for=.14, startup=False) -> Observation:
        deadline = None if timeout is None else time.monotonic() + timeout
        stable_since = None
        last_scene = None
        date_acknowledged = False
        file_update_acknowledged = False
        closed_banners = []
        closed_songs = []

        def new_panel(sample, history, limit, threshold):
            if len(history) >= limit:
                return False
            for old in history:
                delta = cv2.absdiff(sample, old)
                if delta.mean() <= threshold and (delta.mean(axis=2) > 35).mean() < .06:
                    return False
            return True

        bonus_acknowledged = set()
        bonus_clicks = 0
        login_flow = False
        reward_closed = False
        achievement_clicks = 0
        achievement_retry_at = 0
        game_entered = set()
        update_confirmed = False
        notice_closed = False
        unknown_since = None
        displaced_at = None
        notice_seen = None
        next_tap = 0
        while True:
            try:
                observation = self.observe()
            except SessionDisplaced as error:
                if not startup or 'home' not in scenes or error.observation is None:
                    raise
                if displaced_at is not None:
                    if time.monotonic() - displaced_at >= 8:
                        raise
                    self.inputs.pause(.3)
                    continue
                button = self.displaced_button(error.observation)
                if button is None:
                    if notice_seen is None:
                        notice_seen = time.monotonic()
                    if time.monotonic() - notice_seen >= 12:
                        raise
                    self.inputs.pause(.5)
                    continue
                x, y, w, h = button
                self.inputs.click(int(x + w/2), int(y + h/2))
                displaced_at = time.monotonic()
                login_flow = True
                game_entered.clear()
                stable_since = last_scene = unknown_since = None
                continue
            if startup and 'home' in scenes:
                if observation.scene == 'holowork':
                    from .holowork import HoloWorkRunner
                    if HoloWorkRunner(self).read(observation).kind in {'working', 'completed'}:
                        return self.leave_menu('holowork', {'home'})
                if observation.scene in {'event_missions', 'event_home', 'event_list', 'raft_continue',
                                         'raft_setup', 'cooking_setup', 'jump_setup'}:
                    return self.to_home()
                back = {'multi_portal': 'live_portal', 'solo_setup': 'song_select',
                        'live_unit': 'multi_portal',
                        'song_select': 'live_portal', 'live_portal': 'home',
                        'minigame_portal': 'home', 'main_menu': 'home'}
                if observation.scene in back:
                    for _ in range(3):
                        expected = back[observation.scene]
                        targets = {expected, 'home'}
                        if observation.scene == 'live_unit':
                            targets.add('main_menu')
                        observation = self.leave_menu(observation.scene, targets)
                        if observation.scene == 'home':
                            return observation
                    raise NavigationError('無法從選單返回樂園')
                if observation.scene not in {None, 'home', 'game_title', 'game_title_ready',
                                              'game_title_loading', 'game_update', 'file_update', 'notifications',
                                              'login_bonus_standard', 'login_reward', 'date_changed',
                                              'expired_conversion', 'holowork_get', 'live_achievement'}:
                    raise NavigationError(f'定時登入遇到其他畫面：{observation.scene}')
                if observation.scene == 'notifications' and not notice_closed:
                    self.inputs.key(0x1B, .08)
                    notice_closed = True
                    stable_since = last_scene = unknown_since = None
                    continue
                if observation.scene is None and observation.image is not None:
                    song = self.login_song_close(observation)
                    if song is not None:
                        cover = cv2.resize(observation.image[82:550, 82:550], (20, 20),
                                           interpolation=cv2.INTER_AREA)
                        if new_panel(cover, closed_songs, 12, 20):
                            self.save(observation, 'login-song')
                            self.inputs.click(*song)
                            closed_songs.append(cover)
                            stable_since = last_scene = unknown_since = None
                            self.inputs.pause(.65)
                            continue
                    close = self.login_banner_close(observation.image)
                    if close is not None:
                        sample = cv2.resize(observation.image[125:595, 220:1060], (24, 14),
                                            interpolation=cv2.INTER_AREA)
                        if new_panel(sample, closed_banners, 10, 25):
                            self.save(observation, 'login-banner')
                            self.inputs.click(*close)
                            closed_banners.append(sample)
                            stable_since = last_scene = unknown_since = None
                            self.inputs.pause(.65)
                            continue
                if observation.scene is not None:
                    unknown_since = None
                elif login_flow and not update_confirmed and not self._unknown_recovery_used:
                    if unknown_since is None:
                        unknown_since = time.monotonic()
                    elif time.monotonic() - unknown_since >= 4 and not self.login_continuation_button(observation):
                        observation = self._probe_unknown_home_overlay(observation, login=True)
            recovery = None
            bonus_key = None
            if observation.scene in {'login_bonus_standard', 'login_reward', 'expired_conversion'}:
                bonus_key = self.login_page_key(observation)
            if 'home' in scenes:
                if observation.scene == 'file_update' and not file_update_acknowledged:
                    recovery = self.file_update_button
                elif observation.scene == 'date_changed' and not date_acknowledged:
                    recovery = self.date_change_button
                elif observation.scene == 'login_bonus_standard' and bonus_key not in bonus_acknowledged:
                    recovery = self.standard_login_bonus_button
                elif observation.scene == 'login_reward' and bonus_key not in bonus_acknowledged:
                    recovery = self.login_reward_button
                elif observation.scene == 'expired_conversion' and bonus_key not in bonus_acknowledged:
                    recovery = self.expired_conversion_button
                elif observation.scene is None and login_flow:
                    # After verified login/reset, an unfamiliar illustration
                    # may hide its title. Its exact continuation footer is
                    # sufficient here, but never in an arbitrary game scene.
                    key = ('startup_reward', self.login_page_key(observation))
                    if key not in bonus_acknowledged and self.login_continuation_button(observation):
                        bonus_key = key
                        recovery = self.login_continuation_button
                elif observation.scene == 'holowork_get' and not reward_closed:
                    recovery = self.received_reward_button
                elif (observation.scene == 'live_achievement' and achievement_clicks < 2
                      and time.monotonic() >= achievement_retry_at):
                    recovery = self.live_achievement_button
                elif observation.scene == 'game_title' and observation.scene not in game_entered:
                    recovery = self.game_title_button
                elif observation.scene == 'game_title_ready' and (
                        time.monotonic() >= next_tap if startup else observation.scene not in game_entered):
                    recovery = self.game_title_ready_button
                elif observation.scene == 'game_update' and not update_confirmed:
                    recovery = self.game_update_button
            button = recovery(observation) if recovery is not None else None
            title_tap = startup and observation.scene == 'game_title_ready'
            if title_tap and deadline is not None and time.monotonic() >= deadline:
                button = None
            if button is not None:
                if bonus_key is not None and bonus_clicks >= 12:
                    raise NavigationError('登入獎勵頁數已達上限，請檢查錄影')
                x, y, w, h = button
                self.inputs.click(int(x+w/2), int(y+h/2))
                if observation.scene in {'game_title_ready', 'game_update', 'login_reward', 'login_bonus_standard'} and isinstance(self.inputs, Inputs):
                    self.inputs.clear_footer()
                login_flow |= observation.scene in {'game_title_ready', 'date_changed'} or (
                    startup and observation.scene in {'game_title', 'login_bonus_standard', 'login_reward'})
                date_acknowledged |= observation.scene == 'date_changed'
                if bonus_key is not None:
                    bonus_acknowledged.add(bonus_key)
                    bonus_clicks += 1
                    reward_closed = False
                elif observation.scene == 'holowork_get':
                    reward_closed = True
                elif observation.scene == 'live_achievement':
                    achievement_clicks += 1
                    achievement_retry_at = time.monotonic() + 3
                    reward_closed = False
                elif observation.scene in {'game_title', 'game_title_ready'}:
                    game_entered.add(observation.scene)
                    if title_tap:
                        next_tap = time.monotonic() + 2
                elif observation.scene == 'file_update':
                    file_update_acknowledged = True
                    game_entered.clear()
                    login_flow = False
                elif observation.scene == 'game_update':
                    update_confirmed = True
                    login_flow = False
                    game_entered.discard('game_title')
                if timeout is not None and not title_tap:
                    deadline = time.monotonic() + (900 if observation.scene == 'game_update' else timeout)
                stable_since = last_scene = None
                continue
            if observation.scene in scenes:
                if observation.scene != last_scene:
                    stable_since = time.monotonic()
                if time.monotonic() - stable_since >= stable_for:
                    return observation
                last_scene = observation.scene
            else:
                stable_since = None
                last_scene = None
            if deadline is not None and time.monotonic() >= deadline:
                evidence = self.save(observation, 'unknown')
                raise NavigationError(f'等待畫面逾時：{", ".join(scenes)}；{evidence}')
            time.sleep(.07 if last_scene is not None else .12)

    def event_home_controls(self, observation):
        # Reward badges overlap the old task-icon template. Verify independent
        # menu words instead of depending on badge state, artwork or UI colour.
        for expected, roi in (
            (r'^兌[換换]所$', (1160, 200, 115, 65)),
            (r'^活動排名$', (320, 590, 200, 60)),
            (r'^(?:[♫♪🎵]\s*)?Live$', (910, 605, 175, 70))):
            # Let Maa detect the word without interpreting an emoji character
            # class; Python then validates the complete, constrained label.
            capture = 'Live$' if roi[0] == 910 else expected
            hits = [item for item in self.text(observation, capture, roi)
                    if re.fullmatch(expected, getattr(item, 'text', '').strip())]
            if len(hits) != 1:
                return False
        headings = self.text(observation, r'^(遊玩方式|活動加成|众活動加成)$', (20, 20, 370, 65))
        words = {getattr(item, 'text', '').strip().removeprefix('众') for item in headings}
        return words == {'遊玩方式', '活動加成'}

    def login_song_close(self, observation):
        hint = r'^(?:[點点][擊击按][關关][閉闭]|TAP\s+TO\s+CLOSE)$'
        footer = self.text(observation, hint, (555, 628, 165, 80))
        if len(footer) != 1 or not re.fullmatch(hint, footer[0].text.strip(), re.I):
            return None
        labels = self.text(observation, '^(EASY|NORMAL|HARD|EXPERT)$', (640, 460, 620, 90))
        if [hit.text.strip() for hit in sorted(labels, key=lambda hit: hit.box[0])] != [
                'EASY', 'NORMAL', 'HARD', 'EXPERT']:
            return None
        x, y, w, h = footer[0].box
        return x + w // 2, y + h // 2

    @staticmethod
    def circular_close(image, left, top):
        if image is None or image.shape[:2] != (720, 1280):
            return None
        icon = cv2.cvtColor(image[top:top+92, left:left+92], cv2.COLOR_BGR2HSV)[:, :, 1]
        template = np.zeros((63, 63), np.uint8)
        cv2.circle(template, (31, 31), 27, 255, 4)
        for y in (22, 40):
            cv2.line(template, (22, y), (40, 62-y), 255, 7)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(icon, template, cv2.TM_CCOEFF_NORMED))
        if score < .70:
            return None
        center = icon[y+12:y+51, x+12:x+51]
        if cv2.matchTemplate(center, template[12:51, 12:51], cv2.TM_CCOEFF_NORMED)[0, 0] < .72:
            return None
        return left + x + 31, top + y + 31

    @staticmethod
    def login_banner_close(image):
        close = Navigator.circular_close(image, 1042, 68)
        if close is None:
            return None
        edges = cv2.Canny(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), 50, 130)
        if np.mean(edges[125:595, 220:1060] > 0) < .035:
            return None
        if any(np.mean(region > 0) > .012 for region in
               (edges[125:595, :200], edges[605:695, 220:1060], edges[170:595, 1070:])):
            return None
        return close

    def file_update_button(self, observation):
        title = r'^有新的[檔档]案更新$'
        button = r'^前往[標标][題题][畫画]面$'
        for pattern, roi in ((title, (450, 290, 390, 140)), (button, (980, 600, 260, 105))):
            hits = [item for item in self.text(observation, pattern, roi)
                    if re.fullmatch(pattern, item.text.strip())]
            if len(hits) != 1:
                return None
        return tuple(hits[0].box)

    def date_change_button(self, observation):
        labels = [item for item in self.text(observation, '^日期已變更$', (450, 290, 390, 140))
                  if getattr(item, 'text', '').strip() == '日期已變更']
        if len(labels) != 1:
            return None
        buttons = [item for item in self.text(observation, '^OK$', (980, 600, 260, 105))
                   if getattr(item, 'text', '').strip() == 'OK']
        return tuple(buttons[0].box) if len(buttons) == 1 else None

    def expired_conversion_button(self, observation):
        expected = r'^超過期限\s*[，,]?\s*已轉換$'
        titles = [item for item in self.text(observation, expected, (520, 145, 250, 65))
                  if re.fullmatch(expected, getattr(item, 'text', '').strip())]
        if len(titles) != 1:
            return None
        expected = r'^[✓✔√]?\s*OK[!！]?$'
        buttons = [item for item in self.text(observation, expected, (780, 505, 205, 75))
                   if re.fullmatch(expected, getattr(item, 'text', '').strip())]
        return tuple(buttons[0].box) if len(buttons) == 1 else None

    def gift_transfer_dialogue(self, observation):
        lines = self.text(observation, '.+', (200, 610, 850, 60))
        signature = '|'.join(getattr(item, 'text', '').strip() for item in lines)
        if not known_gift_line(signature):
            return None
        if observation.scene == 'park_dialogue' and self.park_dialogue_footer(observation):
            return signature
        keys = [item for item in self.text(observation, '^E$', (975, 665, 40, 45))
                if getattr(item, 'text', '').strip() == 'E']
        return signature if len(keys) == 1 else None

    def park_dialogue_footer(self, observation):
        if observation.image is None:
            return False
        frame = observation.image
        if frame[665:712, 973:1020].shape[:2] != (47, 47):
            return False
        arrow = cv2.inRange(frame[668:715, 1015:1067], (220,)*3, (255,)*3)
        shapes = cv2.connectedComponentsWithStats(arrow)[2][1:]
        tips = [(x, y, w, h) for x, y, w, h, area in shapes
                if 6 <= x <= 14 and 9 <= y <= 32 and 21 <= w <= 29 and 11 <= h <= 18 and 155 <= area <= 255]
        if not tips:
            keycap = frame[665:710, 975:1015]
            spread = keycap.max(axis=2) - keycap.min(axis=2)
            centre = spread[11:37, 7:33]
            if (centre > 55).mean() < .75 or (spread > 55).mean() > .55:
                return False
            keys = self.text(observation, '^E$', (975, 665, 40, 45))
            return len(keys) == 1 and keys[0].text.strip() == 'E'
        if len(tips) != 1:
            return False
        x, y, w, h = tips[0]
        tip = arrow[y:y+h, x:x+w]
        if cv2.countNonZero(tip[:4]) < 2 * cv2.countNonZero(tip[-4:]):
            return False
        key = self.vision.images['park_dialogue_next'][:, :31]
        return cv2.minMaxLoc(template_scores(frame[665:712, 973:1020], key, 'park_dialogue_next'))[1] >= .86

    def login_page_key(self, observation):
        # Page text distinguishes consecutive rewards of the same layout;
        # animated illustrations must not re-arm an unchanged reward page.
        if observation.image is None:
            return observation.scene
        words = self.text(observation, '.+', (80, 70, 1120, 530))
        return (observation.scene, tuple(sorted(re.sub(r'\s+', '', item.text)
                                               for item in words)))

    def login_reward_button(self, observation):
        # Recognize the meaning of the page, never a character, illustration,
        # event name or colour. The footer authorizes a blank-area click.
        titles = self.text(observation, '.+', (60, 30, 1160, 510))
        words = ' '.join(getattr(item, 'text', '').strip() for item in titles)
        if not (re.search(r'LOGIN', words, re.I) and re.search(r'BONUS', words, re.I)
                or re.search(r'登[入錄]\s*(獎勵|禮)', words)):
            if observation is None or not self.login_reward_deadline(observation):
                return None
            # Some rewards have only illustrated lettering. The countdown in
            # the upper-right corner and the exact centered footer still agree.
            footer = (589, 627, 103, 30)
            hints = self.text(observation, '^點擊繼續$', footer, only_rec=True)
            return footer if len(hints) == 1 and hints[0].text.strip() == '點擊繼續' else None
        button = self.login_continuation_button(observation)
        if button:
            return button
        footer = (589, 627, 103, 30)
        hints = self.text(observation, '^點擊繼續$', footer, only_rec=True)
        return footer if len(hints) == 1 and hints[0].text.strip() == '點擊繼續' else None

    def login_reward_deadline(self, observation):
        expected = r'^[●◷Q]?\s*\d{4}/\d{1,2}/\d{1,2}\s*\d{1,2}:\d{2}$'
        labels = self.text(observation, expected, (970, 20, 292, 53))
        return len(labels) == 1 and bool(re.fullmatch(expected, labels[0].text.strip()))

    def login_continuation_button(self, observation):
        expected = r'^(?:點擊(?:繼續|空白處|空白區域|任意位置|畫面)(?:繼續|領取)?|TAP\s+TO\s+CONTINUE)$'
        hints = [item for item in self.text(observation, expected, (60, 550, 1160, 155))
                 if re.fullmatch(expected, getattr(item, 'text', '').strip(), re.I)]
        if not hints:
            # Animated decorative footers can evade text detection. Read only
            # the continuation strip, without depending on its illustration.
            hints = [item for item in self.text(observation, expected, (560, 625, 180, 50), only_rec=True)
                     if re.fullmatch(expected, getattr(item, 'text', '').strip(), re.I)]
        if len(hints) != 1:
            return None
        # The footer itself is a non-purchase blank-area continuation surface.
        return tuple(hints[0].box)

    def received_reward_button(self, observation):
        titles = [item for item in self.text(observation, '^GET!$', (530, 20, 230, 110))
                  if getattr(item, 'text', '').strip() == 'GET!']
        if len(titles) != 1:
            return None
        hints = [item for item in self.text(observation, '^點擊關閉$', (480, 600, 350, 105))
                 if getattr(item, 'text', '').strip() == '點擊關閉']
        return tuple(hints[0].box) if len(hints) == 1 else None

    def standard_login_bonus_button(self, observation):
        titles = [getattr(item, 'text', '').strip() for item in self.text(
            observation, r'^(LOGIN|BONUS)$', (680, 100, 440, 180))
            if getattr(item, 'text', '').strip() in {'LOGIN', 'BONUS'}]
        if len(titles) != 2 or set(titles) != {'LOGIN', 'BONUS'}:
            return None
        hints = [item for item in self.text(observation, '^點擊繼續$', (800, 580, 200, 55))
                 if getattr(item, 'text', '').strip() == '點擊繼續']
        return tuple(hints[0].box) if len(hints) == 1 else None

    def live_rank_up_button(self, observation):
        for pattern, roi in (
            (r'^RANK$', (370, 67, 290, 108)),
            (r'^UP$', (665, 67, 155, 108)),
            (r'^夢幻\s*Rank$', (545, 182, 190, 47)),
        ):
            hits = [item for item in self.text(observation, pattern, roi)
                    if re.fullmatch(pattern, getattr(item, 'text', '').strip())]
            if len(hits) != 1:
                return None
        buttons = [item for item in self.text(observation, '^點擊繼續$', (555, 630, 168, 55))
                   if getattr(item, 'text', '').strip() == '點擊繼續']
        return tuple(buttons[0].box) if len(buttons) == 1 else None

    def live_achievement_button(self, observation):
        titles = [item for item in self.text(observation, '^達成獎勵$', (500, 90, 280, 90))
                  if getattr(item, 'text', '').strip() == '達成獎勵']
        if len(titles) != 1:
            return None
        words = [re.sub(r'\s+', '', getattr(item, 'text', '')).casefold() for item in self.text(
            observation, r'^(HI-SCORE|最大[Cc]ombo|[Ff]ull\s*[Cc]ombo)$', (240, 180, 760, 340))]
        if len(words) != 3 or set(words) != {'hi-score', '最大combo', 'fullcombo'}:
            labels = (
                (r'^HI-SCORE$', (267, 207, 145, 50)),
                (r'^最大[Cc]ombo$', (690, 204, 160, 51)),
                (r'^[Ff]ull\s*[Cc]ombo$', (693, 429, 158, 51)),
            )
            if any(len(self.text(observation, pattern, roi)) != 1 for pattern, roi in labels):
                return None
        close = self.circular_close(observation.image, 996, 58)
        if close is None:
            return None
        x, y = close
        return (x - 30, y - 30, 60, 60)

    def game_update_button(self, observation):
        amount = r'[0-9]+(?:[.][0-9]+)?\s*[KkMmGg][Bb]'
        download = r'下[載载]\s*[:：]\s*'
        labels = self.text(observation, '.+', (535, 362, 210, 44))
        line = ''.join(item.text.strip() for item in sorted(labels, key=lambda item: item.box[0]))
        if not re.fullmatch(download + amount, line):
            return None
        checks = (
            (r'^[將将]下[載载]新增[檔档]案$', (500, 312, 280, 57)),
            (r'^[×xX✕]?\s*取消$', (795, 630, 160, 58)),
            (r'^[✓✔√]?\s*OK$', (1035, 630, 147, 58)),
        )
        for pattern, roi in checks:
            hits = [item for item in self.text(observation, pattern, roi)
                    if re.fullmatch(pattern, getattr(item, 'text', '').strip())]
            if len(hits) != 1:
                return None
        return tuple(hits[0].box)

    def game_title_header(self, observation):
        # The version and engine mark stay in place on the animated title.
        versions = [item for item in self.text(observation, r'^ver[.]\s*[0-9]+(?:[.][0-9]+){2}$', (10, 10, 210, 65))
                    if re.fullmatch(r'ver[.]\s*[0-9]+(?:[.][0-9]+){2}', getattr(item, 'text', '').strip())]
        if len(versions) != 1:
            return False
        engine = [item for item in self.text(observation, '^CRIWARE$', (1000, 10, 120, 95))
                  if getattr(item, 'text', '').strip() == 'CRIWARE']
        return len(engine) == 1

    def game_title_loading(self, observation):
        expected = r'^Loading[.⋯…]*$'
        labels = self.text(observation, expected, (408, 630, 220, 33))
        return (sum(bool(re.fullmatch(expected, item.text.strip())) for item in labels) == 1
                and self.game_title_header(observation))

    def game_title_button(self, observation, *, ready=False):
        if not self.game_title_header(observation):
            return None
        expected = r'^TAP\s*TO\s*START$' if ready else '^登入$'
        roi = (520, 630, 240, 70) if ready else (540, 620, 200, 90)
        buttons = [item for item in self.text(observation, expected, roi)
                   if re.fullmatch(expected, getattr(item, 'text', '').strip())]
        return tuple(buttons[0].box) if len(buttons) == 1 else None

    def game_title_ready_button(self, observation):
        if self.game_title_button(observation, ready=True):
            return (127, 575, 2, 2)
        return None

    def text(self, observation: Observation, expected: str, roi=None, *, only_rec=False):
        # This is recognition only. The OCR pipeline has no input action.
        node = {'recognition': 'OCR', 'expected': [expected], 'threshold': .75,
                'only_rec': only_rec}
        if roi is not None:
            node['roi'] = list(roi)
        detail = self.context.run_recognition('DailyOCR', observation.image,
                                              {'DailyOCR': node})
        return list(detail.filtered_results) if detail and detail.hit else []

    def click_text(self, source: str, text: str, destination: str, *, roi=None, offset_x=0):
        gift = (source == 'main_menu' and text == '^禮物$' and destination == 'gifts'
                and roi == (20, 170, 170, 300) and not offset_x)
        initial = self.wait_for({source}, timeout=8) if gift else self.wait_for({source})
        deadline = time.monotonic() + 8 if gift else None

        def find_button(frame):
            if deadline is not None and time.monotonic() >= deadline:
                raise NavigationError('未確認主選單禮物入口')
            if frame.scene == source:
                matches = self.text(frame, text, roi)
                if len(matches) == 1:
                    return matches[0].box
                if gift and not matches:
                    labels = self.text(frame, text, (60, 330, 46, 27), only_rec=True)
                    if len(labels) == 1 and labels[0].text.strip() == '禮物':
                        return (60, 290, 46, 46)
                if not matches and source == 'home' and text in ('^Live$', '^任務$'):
                    icons = self.vision.toolbar_icons(frame.image)
                    if len(icons) >= 2:
                        return icons.get(text[1:-1])

        _, (x, y, w, h) = wait_for_frame(self, find_button, observation=initial)
        self.inputs.click(int(x+w/2)+offset_x, int(y+h/2))
        if gift:
            return self.wait_for({'gifts'}, timeout=10)
        return self.wait_for({destination} if isinstance(destination, str) else destination)

    def _probe_unknown_home_overlay(self, observation, *, login=False):
        """One blank-area click, only while recovering the park or login."""
        if (self._unknown_recovery_used or observation.scene is not None
                or self._last_known_scene not in {None, 'home', 'game_title', 'game_title_ready',
                                                  'date_changed',
                                                  'login_bonus_standard', 'login_reward'}
                or observation.image is None or self.park_dialogue_footer(observation)
                or self.vision.match(observation.image, 'park_dialogue_next')):
            return observation
        if self.text(observation, r'^(目前分數|下一關卡|退出|要繼續遊玩嗎\s*[？?]?)$', (370, 60, 550, 430)):
            return observation
        gray = cv2.cvtColor(observation.image, cv2.COLOR_BGR2GRAY)
        x, y = (128, 576) if login else (640, 697)
        patch = gray[y-15:y+16, x-40:x+41]
        # Don't click on a dark/blank capture, text, or the edge of a control.
        if (cv2.meanStdDev(gray)[1].item() < 10 or cv2.meanStdDev(patch)[1].item() > 18
                or cv2.countNonZero(cv2.Canny(patch, 40, 100)) > .015 * patch.size
                or self.text(observation, '.+', (x-75, y-28, 150, 51))):
            return observation
        self._unknown_recovery_used = True
        self.save(observation, 'home-unknown-before-blank-click')
        self.inputs.click(x, y)
        deadline = time.monotonic()+5
        while time.monotonic() < deadline:
            self.inputs.pause(.2)
            observation = self.observe()
            if observation.scene is not None:
                break
        return observation

    def leave_menu(self, source, destinations):
        self.inputs.click(1223, 55)
        try:
            return self.wait_for(destinations, timeout=3, stable_for=.45)
        except NavigationError:
            frame = self.observe()
            if frame.scene == source:
                self.inputs.click(1223, 55)
            elif frame.scene and frame.scene not in destinations:
                raise
            return self.wait_for(destinations, timeout=12, stable_for=.45)

    def close_other_menu(self):
        for attempt in range(4):
            page = self.wait_for({'other_menu', 'main_menu', 'home'}, timeout=6,
                                 stable_for=.55 if attempt else .14)
            if page.scene != 'other_menu':
                return page
            if attempt == 3:
                break
            buttons = self.text(page, '取消$', (990, 610, 240, 100))
            if len(buttons) != 1:
                continue
            x, y, w, h = buttons[0].box
            cx, cy = int(x+w/2), int(y+h/2)
            if 1050 <= cx <= 1170 and 640 <= cy <= 680:
                self.inputs.click(cx, cy)
        raise NavigationError(f'其他選單未關閉：{self.save(page, "other-menu-stuck")}')

    def to_home(self):
        observation = self.observe()
        if observation.scene is None and (close := self.high_low_idle_table(observation)):
            x, y, w, h = close.box
            self.inputs.click(x+w//2, y+h//2)
            return self.wait_for({'home'})
        # The continuation footer on dated login rewards pulses in opacity.
        timeout = 12 if observation.scene is None and self.login_reward_deadline(observation) else 3
        deadline = time.monotonic()+timeout
        while observation.scene is None and time.monotonic() < deadline:
            self.inputs.pause(.2)
            observation = self.observe()
        if observation.scene is None:
            if close := self.high_low_idle_table(observation):
                x, y, w, h = close.box
                self.inputs.click(x+w//2, y+h//2)
                return self.wait_for({'home'})
            observation = self._probe_unknown_home_overlay(observation)
        if observation.scene is None:
            observation, _ = wait_for_frame(self, lambda frame: frame.scene, observation=observation)
        if observation.scene in {'game_title', 'game_title_ready', 'game_title_loading', 'game_update', 'file_update'}:
            return self.wait_for({'home'})
        if observation.scene in {'date_changed', 'login_bonus_standard', 'login_reward', 'expired_conversion'}:
            return self.wait_for({'home'})
        if observation.scene in {'live_achievement', 'live_rank_up'}:
            from .live import SoloLiveRunner
            observation = SoloLiveRunner(self).finish_result(observation)
        if observation.scene == 'holowork_get':
            observation = self.wait_for({'home', 'live_result', 'song_select', 'solo_setup',
                                         'holowork', 'daily_missions', 'achievements',
                                         'event_missions', 'gifts'}, timeout=45)
        if (observation.scene == 'park_dialogue' or self.vision.match(observation.image, 'park_dialogue_next')
                or (observation.scene == 'home' and self.gift_transfer_dialogue(observation))):
            raise NavigationError('角色對話尚未結束，未嘗試其他選單')
        if observation.scene == 'notifications':
            self.inputs.key(0x1B, .08)
            return self.wait_for({'home'}, timeout=45)
        if observation.scene in {'fishing_result', 'fishing_failure'}:
            return self.click_text(observation.scene, r'^[×xX✕]?\s*取消$', 'home', roi=(720, 620, 230, 80))
        if observation.scene == 'other_menu':
            observation = self.close_other_menu()
        if observation.scene == 'live_result':
            # Recover a result left open by an earlier run without starting or
            # counting another song. This path only advances reward pages.
            from .live import SoloLiveRunner
            observation = SoloLiveRunner(self).finish_result(observation)
        if observation.scene in {'raft_continue', 'multi_replay'}:
            current = self.capture_frame()
            replay = self.replay_exit(current)
            if replay is None or replay[0] != observation.scene:
                raise NavigationError('未確認相同結算畫面的退出選項')
            self.inputs.click(*replay[1])
            destinations = ({'raft_setup', 'minigame_portal', 'home'} if observation.scene == 'raft_continue'
                            else {'multi_portal', 'live_portal', 'home'})
            observation = self.wait_for(destinations, timeout=20)
        if observation.scene == 'jump_result':
            from .jump import JumpRunner
            observation = JumpRunner(self).finish_result()
        if observation.scene == 'cooking_result':
            from .minigames import MinigameResults
            observation = MinigameResults(self, 'cooking').finish_result()
        if observation.scene == 'energy_settings':
            observation = self.cancel_energy_settings()
        for _ in range(4):
            destination = {'cooking_setup': 'minigame_portal', 'jump_setup': 'minigame_portal',
                           'raft_setup': 'minigame_portal',
                           'gifts': 'main_menu',
                           'multi_portal': 'live_portal',
                           'live_unit': 'multi_portal',
                           'event_missions': 'event_home', 'event_home': 'event_list',
                           'solo_setup': 'song_select', 'song_select': 'live_portal'}.get(observation.scene)
            if destination is None:
                break
            destinations = {destination}
            if observation.scene in {'cooking_setup', 'jump_setup', 'raft_setup', 'gifts'}:
                # These pages can also close directly to the park.
                destinations.add('home')
            if observation.scene in {'event_missions', 'event_home'}:
                destinations.update({'event_list', 'home'})
            if observation.scene == 'live_unit':
                destinations.update({'main_menu', 'home'})
            if observation.scene in {'solo_setup', 'song_select', 'multi_portal', 'live_unit'}:
                observation = self.leave_menu(observation.scene, destinations)
                continue
            self.inputs.click(1223, 55)
            if observation.scene == 'gifts':
                try:
                    observation = self.wait_for(destinations, timeout=5)
                except NavigationError:
                    # The claim animation can swallow the first close. Retry
                    # only if a fresh observation still shows the gift box.
                    if self.observe().scene != 'gifts':
                        raise
                    self.inputs.click(1223, 55)
                    observation = self.wait_for(destinations)
            elif observation.scene in {'event_missions', 'event_home'}:
                observation = self.wait_for(destinations, timeout=10)
            else:
                observation = self.wait_for(destinations)
        if observation.scene == 'home':
            return observation
        if observation.scene in {'park_map', 'fishing_map_second'}:
            # A modal information card disables the background X and M key.
            # Close its observed X before closing the map itself.
            card_close = self.vision.match(observation.image, 'map_card_close')
            if card_close:
                x, y, w, h = card_close.box
                self.inputs.click(x+w//2, y+h//2)
                deadline = time.monotonic()+5
                while self.vision.match(self.observe().image, 'map_card_close'):
                    if time.monotonic() >= deadline:
                        raise NavigationError('地圖資訊卡尚未關閉')
                    self.inputs.pause(.15)
            self.inputs.click(1223, 55)
            return self.wait_for({'home'})
        if observation.scene == 'holowork':
            from .holowork import HoloWorkRunner
            assignment = HoloWorkRunner(self).read(observation).kind == 'assignment'
            self.inputs.click(1223, 55)
            if assignment:
                # Back from team selection opens the work board, not the park.
                # Verify its state before issuing the second Back.
                deadline = time.monotonic()+8
                work = HoloWorkRunner(self)
                while time.monotonic() < deadline:
                    observation = self.observe()
                    if observation.scene == 'home':
                        return observation
                    if work.read(observation).kind in {'available', 'working', 'completed'}:
                        self.inputs.click(1223, 55)
                        break
                    self.inputs.pause(.2)
            return self.wait_for({'home'})
        # These screens have the visibly recorded close button at top right.
        if observation.scene == 'event_list':
            self.inputs.click(1223, 55)
            return self.wait_for({'home'}, timeout=10)
        if observation.scene in {'live_portal', 'minigame_portal', 'daily_missions',
                                 'achievements', 'event_missions', 'gifts',
                                 'fishing_setup_second', 'main_menu'}:
            self.inputs.click(1223, 55)
            return self.wait_for({'home'})
        evidence = self.save(observation, 'home-unrecognized')
        raise NavigationError(f'目前不在可安全返回樂園的畫面；{evidence}')

    def to_live_portal(self):
        self.to_home()
        return self.click_text('home', '^Live$', 'live_portal', roi=(730, 10, 380, 100))

    def park_role_labels(self, frame):
        labels = self.text(frame, '.+', (0, 0, 1280, 720))
        if (any(t.text.strip() == 'holomem' and t.box[0] < 200 and t.box[1] < 90 for t in labels)
                and any('已解鎖' in t.text and t.box[1] < 90 for t in labels)
                and any(t.text.strip() == '個人檔案' and t.box[1] > 600 for t in labels)):
            return labels
        return []

    def open_park_roles(self, home, *, expected_role=None):
        if home.scene != 'home' or len(self.vision.toolbar_icons(home.image)) < 2:
            raise NavigationError('未確認樂園工具列')
        self.inputs.click(234, 213)
        return self.wait_park_roles(expected_role)

    def wait_park_roles(self, role=None):
        deadline = time.monotonic() + 10
        stable = False
        while time.monotonic() < deadline:
            self.inputs.pause(.4)
            frame = self.capture_frame()
            labels = self.park_role_labels(frame)
            if labels and (role is None or self.park_role_selected(labels, role)):
                if not stable:
                    stable = True
                    continue
                self.save(frame, 'park-roles')
                return labels
            stable = False
        self.save(frame, 'park-role-unconfirmed')
        raise NavigationError('未確認樂園角色選單或角色名稱')

    @staticmethod
    def park_role_selected(labels, role):
        for item in labels:
            x, y, _, _ = item.box
            if 245 < x < 550 and 527 <= y <= 554:
                name = item.text.strip()
                if role == '一' and name in {'轟', '轟一', '轟ー', '轟—'}:
                    return any('ReGLOSS' in t.text and 250 < t.box[0] < 520 and 480 < t.box[1] < 530
                               for t in labels)
                if role == 'Iofi' and re.search(r'[Il]ofifteen$', name, re.I):
                    return True
                if (name.casefold().endswith(role.casefold())
                        or re.match(re.escape(role) + r'(?:\s*[·・•‧.．]\s*|\s+)\S+', name, re.I)):
                    return True
        return False

    @staticmethod
    def park_role_position(labels, role):
        position = Navigator.park_grid(labels).get(role)
        if position is None:
            raise NavigationError('角色未在可見清單中唯一匹配')
        return position

    @staticmethod
    def park_grid(labels):
        grid = {}
        duplicate = set()
        for item in labels:
            x, y, w, h = item.box
            cx, cy = x + w // 2, y + h // 2
            if (227 < cy < 687 and 11 < h < 43 and 0 < w < 132
                    and not item.text.lower().startswith(('hololive', 'dev_'))
                    and not re.fullmatch(r'ID\d期生|Myth|Promise|Advent|ReGLOSS', item.text.strip(), re.I)
                    and any(abs(cx - col) < 16 for col in (666, 789, 912, 1034, 1157))
                    and not (cx > 970 and cy > 579)):
                name = item.text.strip()
                if name.casefold() == 'lofi':
                    name = 'Iofi'
                if name == '7eta':
                    name = 'Zeta'
                if name in grid:
                    duplicate.add(name)
                grid[name] = (cx, cy - 77)
        for name in duplicate:
            grid.pop(name)
        if ('莉莉華' in grid and '螺鈿' in grid and abs(grid['莉莉華'][1] - grid['螺鈿'][1]) < 6
                and any(t.text.strip() == 'ReGLOSS' and t.box[0] > 570 for t in labels)):
            y = grid['莉莉華'][1]
            grid.setdefault('奏', (666, y))
            grid.setdefault('一', (1034, y))
        return grid

    def park_pages(self, labels):
        seen = set()
        for page in range(18):
            grid = self.park_grid(labels)
            if not grid:
                raise NavigationError('無法核對角色清單')
            key = tuple(sorted((name, y // 12) for name, (_, y) in grid.items()))
            if key in seen:
                return
            seen.add(key)
            self.recording.mark('park_page', page=page, grid=grid)
            yield grid
            self.inputs.swipe(850, 525, 335)
            self.inputs.pause(.65)
            labels = self.wait_park_roles()

    def change_park_role(self, role):
        labels = self.park_role_labels(self.capture_frame())
        if labels:
            self.inputs.key(0x1B, .08)
        labels = self.open_park_roles(self.wait_for({'home'}, timeout=150, startup=True))
        if role == ':catalog':
            for grid in self.park_pages(labels):
                pass
            self.inputs.key(0x1B, .08)
            return self.wait_for({'home'}, timeout=15)
        groups = {
            'hololive ID': ('Risu', 'Moona', 'Iofi', 'Ollie', 'Anya', 'Reine', 'Zeta', 'Kaela', 'Kobo'),
            'hololive EN': ('Calliope', 'Kiara', "Ina'nis", 'IRyS', 'Kronii', 'Baelz', 'Shiori',
                            'Bijou', 'Nerissa', 'Fuwawa', 'Mococo'),
            'DEV_IS': ('奏', '莉莉華', '螺鈿', '一')}
        group = next((g for g, members in groups.items() if role in members), '全部')
        tabs = [t for t in labels if t.text.strip() == group and t.box[0] < 180 and 180 < t.box[1] < 660]
        if len(tabs) == 1 and role not in self.park_grid(labels):
            x, y, w, h = tabs[0].box
            self.inputs.click(x + w // 2, y + h // 2)
            labels = self.wait_park_roles()
        for grid in self.park_pages(labels):
            matches = [pos for key, pos in grid.items() if key.casefold() == role.casefold()]
            if len(matches) == 1:
                position = matches[0]
                break
        else:
            raise NavigationError('找不到可辨識的角色')
        if not self.park_role_selected(labels, role):
            self.inputs.click(*position)
            preview = self.wait_park_roles(role)
            confirms = [t for t in preview if t.text.strip().endswith('決定')
                        and 1030 < t.box[0] < 1140 and 610 < t.box[1] < 650]
            if len(confirms) != 1:
                raise NavigationError('未確認樂園角色決定按鈕')
            self.inputs.click(1105, 638)
            self.open_park_roles(self.wait_for({'home'}, timeout=25), expected_role=role)
        self.inputs.key(0x1B, .08)
        home = self.wait_for({'home'}, timeout=15)
        if self.recording:
            self.recording.mark('park_role_verified', role=role)
        return home

    def to_multi_portal(self):
        if self.observe().scene == 'multi_portal':
            return self.wait_for({'multi_portal'}, timeout=5)
        self.to_live_portal()
        return self.click_text('live_portal', '^MULTI$', 'multi_portal', roi=(950, 140, 250, 340))

    def to_minigame_portal(self):
        if self.observe().scene == 'minigame_portal':
            return self.wait_for({'minigame_portal'}, timeout=5)
        self.to_home()
        def games_button(frame):
            if frame.scene != 'home':
                return None
            labels = self.text(frame, '^遊戲$', roi=(730, 10, 380, 100))
            if len(labels) == 1:
                return labels[0].box
            if not labels:
                button = self.vision.match(frame.image, 'home_games_button')
                if button is not None:
                    return button.box
                icons = self.vision.toolbar_icons(frame.image)
                if len(icons) >= 2:
                    return icons.get('遊戲')

        _, (x, y, w, h) = wait_for_frame(self, games_button, observation=self.wait_for({'home'}))
        self.inputs.click(int(x+w/2), int(y+h/2))
        return self.wait_for({'minigame_portal'}, timeout=10)

    def to_solo_setup(self):
        scene = self.observe().scene
        if scene == 'solo_setup':
            return self.wait_for({'solo_setup'})
        if scene != 'song_select':
            if scene != 'live_portal':
                self.to_live_portal()
            self.click_text('live_portal', '^SOLO$', 'song_select', roi=(630, 140, 250, 340))
        selected = False
        for _ in range(10):
            frame = self.observe()
            if frame.scene != 'song_select':
                raise NavigationError('單人選曲畫面已變更')
            slot = selected_difficulty(frame.image, solo=True)
            labels = self.text(frame, '^EXPERT$', (645, 647, 428, 34))
            if slot is not None and len(labels) == 1:
                x, _, w, _ = labels[0].box
                if abs(x+w/2-938) <= 8:
                    if slot == 3:
                        buttons = self.text(frame, '^決定$', (1060, 575, 185, 110))
                        if len(buttons) == 1:
                            x, y, w, h = buttons[0].box
                            self.inputs.click(int(x+w/2), int(y+h/2))
                            return self.wait_for({'solo_setup'})
                    elif not selected:
                        self.inputs.click(938, 625)
                        selected = True
            self.inputs.pause(.12)
        raise NavigationError('未確認單人 EXPERT 與決定按鈕')

    def raft_setup_controls(self, observation):
        challenge = self.text(observation, r'(?i)CHALLENGE|^[0-9]+連勝中$', (12, 360, 185, 95))
        if not any(re.search(r'(?i)CHALLENGE|^[0-9]+連勝中$', item.text.strip()) for item in challenge):
            return False
        play = self.text(observation, '^遊玩$', (980, 610, 260, 85))
        return len(play) == 1 and play[0].text.strip() == '遊玩'

    def replay_exit(self, observation):
        pattern = r'^(要繼續遊玩嗎\s*[？?]?|退出|遊戲|下一關卡|再玩一次|相同遊戲)$'
        lines = self.text(observation, pattern, (370, 133, 550, 347))
        if len(lines) not in (4, 5):
            return None
        points = {}
        for item in lines:
            label = item.text.strip().rstrip('？?').strip()
            if label in points or not re.fullmatch(pattern, label):
                return None
            x, y, w, h = item.box
            points[label] = (x+w//2, y+h//2)
        expected = {'退出': (786, 418), '遊戲': (786, 450)}
        if '下一關卡' in points:
            scene = 'raft_continue'
            expected.update({'要繼續遊玩嗎': (640, 180), '下一關卡': (493, 452)})
        else:
            scene = 'multi_replay'
            expected.update({'要繼續遊玩嗎': (640, 160), '再玩一次': (493, 417), '相同遊戲': (493, 450)})
        if points.keys() == expected.keys() and all(
                abs(points[label][0]-x) < 35 and abs(points[label][1]-y) < 16
                for label, (x, y) in expected.items()):
            return scene, points['退出']
        return None

    def open_raft_portal(self):
        frame = self.observe()
        for _ in range(2):
            if frame.scene is not None:
                break
            self.inputs.pause(.2)
            frame = self.observe()
        if frame.scene in {'home', 'jump_setup', 'cooking_setup', 'jump_result', 'cooking_result',
                            'song_select', 'live_portal', 'solo_setup', 'multi_portal', 'live_result', 'multi_replay'}:
            frame = self.to_minigame_portal()
        if frame.scene == 'minigame_portal':
            self.choose_minigame(frame, r'^(漂漂大亂鬥|Puka ?Puka ?Fight)$', allow_english=True)

    def portal_page(self, frame):
        if frame.scene != 'minigame_portal':
            return None
        image = frame.image
        arrow = cv2.inRange(image[325:395, 1210:1255], (220,)*3, (255,)*3)
        shapes = cv2.connectedComponentsWithStats(arrow)[2][1:]
        if sum(12 <= x <= 21 and 15 <= y <= 23 and 15 <= w <= 23 and 28 <= h <= 37
               and 260 <= area <= 465 for x, y, w, h, area in shapes) != 1:
            return None
        dots = cv2.inRange(image[676:700, 470:810], (220,)*3, (255,)*3)
        current = [int(x+w//2) for x, y, w, h, area in cv2.connectedComponentsWithStats(dots)[2][1:]
                   if 7 <= w <= 13 and 7 <= h <= 13 and 42 <= area <= 130]
        if len(current) == 1 and len(self.vision.find_all(image, 'portal_go', roi=(0, 570, 1280, 85))) == 3:
            return current[0]
        return None

    def to_minigame_setup(self, game):
        title, destination = {'cooking': ('^食材[妙炒]廚房$', 'cooking_setup'),
                              'jump_rope': ('^蹦蹦大跳繩$', 'jump_setup')}[game]
        if self.observe().scene == destination:
            return self.wait_for({destination})
        self.choose_minigame(self.to_minigame_portal(), title)
        return self.wait_for({destination}, timeout=15)

    def choose_minigame(self, portal, title, *, allow_english=False):
        def go_button(frame, retries=5):
            if frame.scene != 'minigame_portal':
                return None
            labels = self.text(frame, title, roi=(20, 470, 1240, 100))
            if len(labels) > 1:
                raise EntryUnavailable('小遊戲標題不唯一，未開始遊玩')
            if len(labels) == 1:
                x, _, width, _ = labels[0].box
                left = max(0, x+width//2-120)
                buttons = self.vision.find_all(frame.image, 'portal_go', roi=(left, 570, 240, 85))
                if not buttons and retries:
                    self.inputs.pause(.15)
                    return go_button(self.observe(), retries - 1)
                if len(buttons) != 1:
                    raise EntryUnavailable('未確認唯一的小遊戲入口')
                return buttons[0].box

        if not allow_english and self.vision.match(portal.image, 'portal_en'):
            raise EntryUnavailable('此任務需要繁體中文遊戲介面，未進行消耗操作')
        visited = []
        for _ in range(12):
            if button := go_button(portal):
                break
            page = self.portal_page(portal)
            self.inputs.pause(.35)
            portal = self.observe()
            if button := go_button(portal):
                break
            if page is None or self.portal_page(portal) != page:
                continue
            if any(abs(page-old) < 5 for old in visited):
                raise EntryUnavailable('已巡覽所有可見小遊戲頁面，未開始遊玩')
            visited.append(page)
            self.inputs.click(1235, 360)
            self.inputs.pause(.85)
            portal = self.wait_for({'minigame_portal'}, timeout=5)
        else:
            raise EntryUnavailable('已達小遊戲翻頁上限，未開始遊玩')
        x, y, w, h = button
        self.inputs.click(int(x+w/2), int(y+h/2))

    def open_energy_settings(self, task):
        scene = {'solo_live': 'solo_setup', 'cooking': 'cooking_setup', 'jump_rope': 'jump_setup'}[task]
        anchor = 'solo_boost_button' if task == 'solo_live' else 'minigame_boost_button'
        _, button = wait_for_frame(self, lambda frame: self.vision.match(frame.image, anchor)
                                   if frame.scene == scene else None)
        x, y, w, h = button.box
        self.inputs.click(x+w//2, y+h//2)
        observation = self.wait_for({'energy_settings'})
        self.save(observation, task+'-energy-settings')
        return observation

    def cancel_energy_settings(self):
        return self.click_text('energy_settings', '取消$', {'solo_setup', 'cooking_setup', 'jump_setup'},
                               roi=(730, 625, 230, 75))

    def to_daily_missions(self):
        self.to_home()
        return self.click_text('home', '^任務$', 'daily_missions', roi=(730, 10, 400, 110))

    def open_notifications(self):
        if self.observe().scene == 'notifications':
            return self.wait_for({'notifications'}, timeout=5)
        self.to_home()
        observation = self.wait_for({'home'}, timeout=5)
        for _ in range(2):
            if observation.scene != 'home':
                break
            self.inputs.click(260, 54)  # Centre of the park's speaker control.
            deadline = time.monotonic() + 3
            while True:
                observation = self.observe()
                if observation.scene == 'notifications':
                    return self.wait_for({'notifications'}, timeout=5)
                if observation.scene not in ('home', None) or time.monotonic() >= deadline:
                    break
                self.inputs.pause(.2)
        self.save(observation, 'notifications-not-opened')
        raise NavigationError('未確認通知面板已開啟')

    def to_holowork(self):
        if self.observe().scene in {'holowork', 'holowork_get', 'holowork_started'}:
            return self.wait_for({'holowork', 'holowork_get', 'holowork_started'})
        self.open_notifications()
        deadline = time.monotonic()+8
        empty_since = None
        while True:
            menu = self.observe()
            if menu.scene != 'notifications':
                raise NavigationError('holoWork 通知頁已變更，未嘗試其他入口')
            buttons = self.text(menu, r'^(?:(?:有)?[已巳]完成.*[Hh]olo\s*[Ww]ork|Some [Hh]olo[Ww]ork is complete[!！]?$)', (20, 90, 500, 545))
            if len(buttons) == 1:
                x, y, w, h = buttons[0].box
                self.inputs.click(int(x+w/2), int(y+h/2))
                return self.wait_for({'holowork'}, timeout=30)
            if not buttons and self.text(menu, r'^(沒有通知|No notifications[.!]?)$', (120, 380, 290, 80)):
                now = time.monotonic()
                if empty_since is None:
                    empty_since = now
                elif now - empty_since >= .6:
                    self.save(menu, 'holowork-notifications-empty')
                    raise EntryUnavailable('通知頁已確認沒有通知，保留現有派遣')
            else:
                empty_since = None
            if time.monotonic() >= deadline:
                self.save(menu, 'holowork-notification-not-found')
                raise EntryUnavailable('通知中沒有可唯一確認的 holoWork 收取入口')
            self.inputs.pause(.2)

    def to_fishing_second(self):
        if self.observe().scene == 'fishing_setup_second':
            return self.wait_for({'fishing_setup_second'}, timeout=5)
        self.to_home()
        # The recording uses M, not a click on the small minimap. Selecting a
        # fishing icon opens an information card; Move is a separate action.
        map_view = self.open_map()
        self.save(map_view, 'map-open')
        map_view = self.center_fishing_map(map_view)
        self.save(map_view, 'lagoon-map')
        hooks = self.wait_for_hooks(map_view)
        map_view = self.observe()
        moved = False
        # Reopen and normalize the overview after a wrong information card;
        # selecting a card pans the map, invalidating earlier coordinates.
        for index in range(min(4, len(hooks))):
            if index:
                self.to_home()
                map_view = self.open_map()
                map_view = self.center_fishing_map(map_view)
                hooks = self.wait_for_hooks(map_view)
            if index >= len(hooks): break
            x, y, w, h = hooks[index].box
            self.inputs.click(x+w//2, y+h//2)
            card = self.wait_for_map_card()
            self.save(card, f'fishing-card-{index}')
            title = self.text(card, '菈米的冰天雪堡', (780, 120, 450, 180))
            if not title:
                continue
            moves = self.map_moves(card, (780, 400, 450, 240))
            if len(moves) != 1:
                raise NavigationError('已找到第二釣點，但無法確認移動按鈕')
            bx, by, bw, bh = moves[0].box
            self.inputs.click(bx+bw//2, by+bh//2)
            moved = True
            break
        if not moved:
            raise NavigationError('未找到菈米的冰天雪堡釣點')
        home = self.wait_for({'home'}, timeout=45)
        self.save(home, 'fishing-arrival')
        self.approach('開始釣魚')
        self.inputs.key(0x45, .12)  # E, from the recorded interaction prompt.
        return self.wait_for({'fishing_setup_second'})

    def high_low_idle_table(self, observation):
        if observation.image is None:
            return None
        close = self.vision.match(observation.image, 'high_low_close')
        if (close is not None
                and len(self.text(observation, r'^投[注註]並開始$', (510, 540, 260, 95))) == 1
                and len(self.text(observation, r'^投[注註]金額為\s*50\s*枚硬幣$', (460, 125, 360, 65))) == 1):
            return close
        return None

    def to_high_low_entry(self):
        # Prefer the daily notification when the game shows it. The map is a
        # verified fallback, and both routes stop at the exact interaction.
        current = self.observe()
        matches = self.text(current, r'^(?:可遊玩|可挑戰)?比大小[！!]?$',
                            (20, 90, 490, 545)) if current.scene == 'notifications' else []
        if len(matches) > 1:
            raise NavigationError('比大小通知不唯一，未進行傳送')
        if matches:
            x, y, w, h = matches[0].box
            self.inputs.click(int(x+w/2), int(y+h/2))
            # Avoid accepting the old park during a teleport fade.
            from .park import ParkPlace, ParkRunner
            ParkRunner(self).wait_for_arrival(ParkPlace('high_low', '', '^比大小$'))
            return self.approach('^比大小$')
        self.to_home()
        for index in range(4):
            if index:
                self.to_home()
            map_view = self.open_map()
            if not self.text(map_view, '電玩巨蛋城', (65, 5, 350, 110)):
                self.inputs.click(75, 530)  # Recorded middle region selector.
                deadline = time.monotonic()+6
                while True:
                    map_view = self.observe()
                    if (map_view.scene == 'park_map' and
                            self.text(map_view, '電玩巨蛋城', (65, 5, 350, 110))):
                        break
                    if time.monotonic() >= deadline:
                        raise NavigationError('無法確認電玩巨蛋城地圖，未選取互動點')
                    self.inputs.pause(.2)
            tabs = self.text(map_view, '^遊玩區域$', (150, 620, 330, 80))
            if len(tabs) != 1:
                raise NavigationError('無法唯一確認電玩巨蛋城的遊玩區域分頁')
            x, y, w, h = tabs[0].box
            self.inputs.click(int(x+w/2), int(y+h/2))
            self.wait_for({'park_map'}, timeout=6)
            self.inputs.click(994, 668)
            self.inputs.pause(.35)
            map_view = self.wait_for({'park_map'}, timeout=6)
            candidates = self.vision.find_all(map_view.image, 'map_game_portal', roi=(150, 95, 1030, 530))
            if index >= len(candidates):
                self.save(map_view, 'arena-no-game-candidate')
                break
            x, y, w, h = candidates[index].box
            self.inputs.click(x+w//2, y+h//2)
            deadline = time.monotonic()+6
            while True:
                card = self.observe()
                if card.scene == 'park_map' and self.vision.match(card.image, 'map_card_close'):
                    break
                if time.monotonic() >= deadline:
                    raise NavigationError('遊戲地圖資訊卡尚未顯示')
                self.inputs.pause(.2)
            self.save(card, 'high-low-map-card')
            title = self.text(card, '^比大小$', (780, 180, 450, 170))
            description = self.text(card, r'^Shiori的卡牌遊戲桌$', (810, 400, 390, 90))
            if len(title) != 1 or len(description) != 1:
                continue
            moves = self.map_moves(card, (780, 480, 450, 100))
            if len(moves) != 1:
                raise NavigationError('比大小資訊卡的移動按鈕不唯一')
            x, y, w, h = moves[0].box
            self.inputs.click(int(x+w/2), int(y+h/2))
            self.wait_for({'home'}, timeout=45)
            return self.approach('^比大小$')
        raise NavigationError('未找到可唯一確認的比大小遊戲桌')

    def map_moves(self, card, roi):
        matches = self.text(card, '^移動$', roi)
        if matches or not self.vision.match(card.image, 'map_card_close'):
            return matches
        return self.text(card, '^移動$', (1005, 518, 54, 31), only_rec=True)

    def wait_for_map_card(self):
        deadline = time.monotonic()+6
        while True:
            card = self.observe()
            if (self.vision.match(card.image, 'map_card_close') and
                    self.text(card, '^釣魚場$', (780, 180, 450, 180))):
                return card
            if time.monotonic() >= deadline:
                self.save(card, 'map-card-not-open')
                raise NavigationError('釣點資訊卡尚未顯示')
            self.inputs.pause(.2)

    def center_fishing_map(self, observation):
        # M centers on the player and each region preserves its last viewport.
        # Use the visible zoom slider's minimum before looking for hooks, so the
        # northern site cannot remain hidden behind the map header/counter.
        if observation.scene == 'park_map':
            self.inputs.click(75, 610)
            self.wait_for({'fishing_map_second'})
        self.inputs.click(994, 668)
        self.inputs.pause(.35)
        return self.wait_for({'fishing_map_second'})

    def approach(self, interaction: str, *, segments=10):
        def prompt(frame):
            if frame.scene is None:
                return None
            if frame.scene != 'home':
                raise NavigationError('接近互動點時畫面已改變，停止移動')
            matches = self.text(frame, interaction, roi=(700, 300, 560, 310))
            if len(matches) <= 1:
                return len(matches)

        for index in range(segments+1):
            observation, count = wait_for_frame(self, prompt)
            if count == 1:
                return observation
            if index < segments:
                self.inputs.key(0x57, .30)  # Bounded W segments from the recording.
                self.inputs.pause(.1)
        self.save(observation, 'interaction-not-reached')
        raise NavigationError(f'未在有限移動距離內找到互動提示：{interaction}')

    def open_map(self):
        for attempt in range(2):
            self.wait_for({'home'}, timeout=5)
            self.inputs.key(0x4D, .18)
            try:
                return self.wait_for({'park_map', 'fishing_map_second'}, timeout=6)
            except NavigationError:
                if attempt or self.observe().scene != 'home':
                    raise
        raise NavigationError('無法開啟地圖')

    def wait_for_hooks(self, observation: Observation, timeout=10):
        deadline = time.monotonic() + timeout
        while True:
            hooks = self.fishing_candidates(observation.image)
            if observation.scene == 'fishing_map_second' and hooks:
                return hooks
            if time.monotonic() >= deadline:
                self.save(observation, 'missing-map-hooks')
                raise NavigationError('地圖中找不到釣魚圖示')
            self.inputs.pause(.2)
            observation = self.observe()

    def fishing_candidates(self, image):
        hooks = self.vision.find_all(image, 'map_fishing_hook', roi=(150, 100, 1020, 590))
        # The player's marker covers the hook at their current fishing site.
        # Locate that destination from two independent, fixed map landmarks.
        # A candidate is never a teleport authorization: the information card's
        # exact place name and Move button are still required before moving.
        clock = self.vision.find_all(image, 'map_clock', roi=(150, 90, 1020, 560))
        shop = self.vision.find_all(image, 'map_shop', roi=(150, 90, 1020, 560))
        if len(clock) == len(shop) == 1:
            def center(box):
                x, y, w, h = box
                return x+w/2, y+h/2
            ca, sa = (center(self.vision.anchors[name]['roi']) for name in ('map_clock', 'map_shop'))
            c, s = center(clock[0].box), center(shop[0].box)
            sx, sy = (s[0]-c[0])/(sa[0]-ca[0]), (s[1]-c[1])/(sa[1]-ca[1])
            if .3 <= sx <= 2 and .3 <= sy <= 2 and abs(sx-sy) <= .12:
                target = center(self.vision.anchors['map_fishing_hook']['roi'])
                x, y = c[0]+sx*(target[0]-ca[0]), c[1]+sy*(target[1]-ca[1])
                if 160 <= x <= 1150 and 110 <= y <= 650:
                    estimate = Match('map_lami_candidate', min(clock[0].score, shop[0].score),
                                     (round(x)-4, round(y)-4, 8, 8))
                    hooks = [estimate]+[h for h in hooks if math.dist(center(h.box), (x,y)) > 30]
        return hooks

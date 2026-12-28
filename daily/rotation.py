import re
import time

import cv2

from .navigation import NavigationError


def check_park_ui(nav, role):
    home = nav.change_park_role(role)
    nav.save(home, 'park-home')
    for route, scene in ((nav.open_notifications, 'notifications'),
                         (nav.to_minigame_portal, 'minigame_portal'),
                         (nav.to_live_portal, 'live_portal'),
                         (nav.to_multi_portal, 'multi_portal')):
        frame = (nav.click_text('live_portal', '^MULTI$', 'multi_portal', roi=(950, 140, 250, 340))
                 if scene == 'multi_portal' else route())
        if frame.scene != scene:
            raise NavigationError(f'未確認 {scene}')
        frame = nav.wait_for({scene}, timeout=8, stable_for=.4)
        nav.save(frame, 'park-' + scene)
        nav.recording.mark('park_ui_verified', role=role, scene=scene)
        if scene != 'live_portal':
            home = nav.to_home()
    return home


def words(labels, box):
    left, top, right, bottom = box
    for label in labels:
        x, y, w, h = label.box
        if left <= x + w / 2 <= right and top <= y + h / 2 <= bottom:
            yield label.text.strip()


def leader_menu(labels):
    return (any('變更隊長' in name for name in words(labels, (45, 0, 300, 109)))
            and any('排序' in name for name in words(labels, (830, 0, 1170, 110)))
            and any('決定' in name for name in words(labels, (1020, 578, 1220, 694))))


def selected_corners(image, position):
    if position is None:
        return False
    x, y = position
    tile = image[y-64:y+65, x-64:x+65]
    if tile.shape[:2] != (129, 129):
        return False
    hsv = cv2.cvtColor(tile, cv2.COLOR_BGR2HSV)
    vivid = (hsv[:, :, 1] > 100) & (hsv[:, :, 2] > 170)
    corners = (slice(4, 23), slice(-23, -4))
    return all(vivid[i, j].mean() > .26 for i in corners for j in corners)


def recover_first_column(nav, frame, labels, target):
    grid = leader_grid(labels)
    if target.casefold() in grid:
        return labels
    hits = []
    for x, y in grid.values():
        if abs(x - 677) >= 19 or not 175 <= y <= 585:
            continue
        if not any(abs(cx - 816) < 19 and abs(cy - y) <= 5 for cx, cy in grid.values()):
            continue
        if any(abs(cx - 539) < 19 and abs(cy - y) <= 6 and name not in target.casefold()
               for name, (cx, cy) in grid.items()):
            continue
        roi = (493, y + 67, 92, 32)
        names = nav.text(frame, '^' + re.escape(target) + '$', roi, only_rec=True)
        if len(names) == 1 and names[0].text.strip().casefold() == target.casefold():
            hits.append(names[0])
    return [*labels, *hits] if len(hits) == 1 else labels


def read_menu(nav, expect=None, *, search=None):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        nav.inputs.pause(.4)
        frame = nav.capture_frame()
        labels = nav.text(frame, '.+', (0, 0, 1280, 720))
        if not leader_menu(labels):
            continue
        if search or expect:
            labels = recover_first_column(nav, frame, labels, search or expect)
        if (not expect or matches_preview(labels, expect)
                or selected_corners(frame.image, leader_grid(labels).get(expect.casefold()))):
            nav.save(frame, 'leader-menu')
            nav.recording.mark('leader_menu', labels=[(t.text, list(t.box)) for t in labels])
            return labels
    nav.save(frame, 'leader-unconfirmed')
    nav.recording.mark('leader_unconfirmed', labels=[(t.text, list(t.box)) for t in labels])
    raise NavigationError('未確認變更隊長選單或預覽')


def matches_preview(labels, name):
    preview = list(words(labels, (20, 540, 430, 666)))
    if name == '一':
        return any(label in {'轟', '轟一', '轟ー', '轟—'} for label in preview) and 'ReGLOSS' in preview
    return any(name.casefold() in label.casefold().replace('拉米', '菈米') for label in preview)


def open_leaders(nav, frame, search=None):
    if frame.scene != 'solo_setup':
        raise NavigationError('需要單人編組畫面')
    labels = nav.text(frame, '.+', (0, 0, 1280, 720))
    nav.recording.mark('leader_setup', labels=[(t.text, list(t.box)) for t in labels])
    if not (any('隊長' in text for text in words(labels, (40, 472, 219, 551)))
            or nav.text(frame, '隊長', (121, 497, 46, 25), only_rec=True)
            or (any('演唱者' in text for text in words(labels, (20, 430, 190, 475)))
                and any('推薦編組' in text for text in words(labels, (1020, 80, 1230, 167)))
                and 'AUTO' in words(labels, (440, 600, 670, 690)))):
        nav.save(frame, 'leader-button-missing')
        raise NavigationError('未確認隊長按鈕')
    nav.inputs.click(135, 510)
    nav.inputs.pause(.5)
    return read_menu(nav, search=search)


def leader_grid(labels):
    result = {}
    for item in labels:
        x, y, w, h = item.box
        cx, cy = x + w // 2, y + h // 2
        name = item.text.strip().casefold().replace('拉米', '菈米')
        if name == 'lofi':
            name = 'iofi'
        elif name == '7eta':
            name = 'zeta'
        if (240 <= cy <= 682 and 10 <= h <= 43 and 0 < w < 142
                and any(abs(cx - col) < 19 for col in (539, 677, 816, 954, 1093))
                and not (cx >= 940 and cy > 573)
                and not name.startswith(('hololive', 'dev_', '設定', '決定'))):
            result[name] = (cx, cy - 83)
    if ('莉莉華' in result and '螺鈿' in result and abs(result['莉莉華'][1] - result['螺鈿'][1]) < 6
            and any(re.fullmatch('DEV[ _]IS', t.text.strip()) for t in labels)):
        y = result['莉莉華'][1]
        result.setdefault('奏', (539, y))
        result.setdefault('一', (954, y))
    return result


def active_leader(labels, target):
    pos = leader_grid(labels).get(target.casefold())
    if not pos:
        return False
    x, y = pos
    return any('設定中' in label for label in words(labels, (x - 30, y - 22, x + 30, y + 22)))


def locate(nav, labels, name):
    for direction in (-1, 1):
        seen = set()
        for _ in range(15):
            grid = leader_grid(labels)
            if name.casefold() in grid:
                return grid[name.casefold()]
            key = tuple(sorted((label, round(x / 138), round(y / 50))
                               for label, (x, y) in grid.items()))
            if key in seen:
                break
            seen.add(key)
            nav.inputs.swipe(746, 380 + direction * 94, 380 - direction * 94)
            nav.inputs.pause(.8)
            labels = read_menu(nav, search=name)
    raise NavigationError(f'未找到隊長 {name}')


def verify_leader(nav, name):
    names = [item.strip() for item in name.split(',')]
    if not all(names):
        raise NavigationError('隊長名稱為空')
    first = nav.capture_frame()
    if leader_menu(nav.text(first, '.+', (0, 0, 1280, 720))):
        nav.inputs.key(0x1B, .08)
        nav.wait_for({'solo_setup'}, timeout=12)
    if nav.observe().scene != 'solo_setup':
        nav.wait_for({'home'}, timeout=150, startup=True)
    labels = open_leaders(nav, nav.to_solo_setup(), names[0])
    for target in names:
        if active_leader(labels, target):
            nav.recording.mark('leader_current', leader=target)
            continue
        position = locate(nav, labels, target)
        for _ in range(4):
            labels = read_menu(nav, search=target)
            candidate = leader_grid(labels).get(target.casefold())
            if candidate is not None:
                if max(abs(a - b) for a, b in zip(position, candidate)) <= 9:
                    break
                position = candidate
        else:
            raise NavigationError('隊長清單尚未穩定')
        nav.inputs.click(*candidate)
        read_menu(nav, target)
        nav.inputs.click(1105, 639)
        frame = nav.wait_for({'solo_setup'}, timeout=12, stable_for=.6)
        nav.save(frame, 'leader-setup')
        labels = open_leaders(nav, frame, target)
        if not active_leader(labels, target) and not matches_preview(labels, target):
            labels = read_menu(nav, target)
        nav.recording.mark('leader_verified', leader=target)
    nav.inputs.key(0x1B, .08)
    return nav.wait_for({'solo_setup'}, timeout=12)

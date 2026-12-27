from types import SimpleNamespace

import pytest

from daily.navigation import Navigator
from daily.rotation import active_leader, leader_grid, leader_menu, matches_preview


def label(name, cx, cy):
    return SimpleNamespace(text=name, box=(cx-21, cy-10, 42, 20))


def test_leader_menu_needs_all_three_fixed_labels():
    menu = [label('變更隊長', 131, 43), label('依holo成員排序', 1055, 60), label('✔決定', 1112, 641)]
    assert leader_menu(menu)
    for i in range(len(menu)):
        assert not leader_menu(menu[:i] + menu[i+1:])


def test_leader_badge_belongs_to_same_column_and_row():
    labels = [label('Mococo', 539, 341), label('設定中', 539, 257),
              label('奏', 539, 570), label('Shiori', 677, 341)]
    assert active_leader(labels, 'Mococo')
    assert not active_leader(labels, '奏')
    assert not active_leader(labels, 'Shiori')


def test_leader_short_names_require_group_and_neighbours():
    labels = [label('莉莉華', 677, 569), label('螺鈿', 816, 568)]
    assert '一' not in leader_grid(labels)
    labels.append(label('DEV_IS', 511, 400))
    assert leader_grid(labels)['一'] == (954, 486)
    assert not matches_preview([label('轟', 90, 602)], '一')
    assert matches_preview([label('轟', 90, 602), label('ReGLOSS', 106, 555)], '一')


def test_park_grid_rejects_occluded_cells_and_section_headers():
    labels = [label('hololive EN', 666, 350), label('小粥', 1034, 320),
              label('決定', 1092, 639), label('部分', 666, 170)]
    assert Navigator.park_grid(labels) == {'小粥': (1034, 243)}


def test_short_name_expands_only_for_known_preview():
    labels = [label('Airani Iofifteen', 410, 548)]
    assert Navigator.park_role_selected(labels, 'Iofi')
    assert not Navigator.park_role_selected(labels, 'Ollie')


def test_grid_excludes_headers_and_duplicate_names():
    labels = [label('ID2期生', 666, 340), label('lofi', 912, 285),
              label('Kaela', 789, 408), label('Kaela', 789, 580)]
    assert Navigator.park_grid(labels) == {'Iofi': (912, 208)}


def test_selection_requires_four_corners():
    import numpy as np
    from daily.rotation import selected_corners
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    for x, y in [(585, 305), (680, 305), (585, 400)]:
        image[y-6:y+20, x-6:x+20] = (255, 180, 30)
    assert not selected_corners(image, (640, 360))
    image[394:420, 674:700] = (255, 180, 30)
    assert selected_corners(image, (640, 360))
    assert not selected_corners(image, (10, 10))


def test_leader_ocr_aliases():
    labels = [label('拉米', 816, 270), label('lofi', 816, 450), label('7eta', 677, 450)]
    assert set(leader_grid(labels)) == {'菈米', 'iofi', 'zeta'}
    assert matches_preview([label('雪花拉米', 150, 600)], '菈米')


def test_park_dev_is_needs_group_header_and_same_row():
    labels = [label('莉莉華', 789, 284), label('螺鈿', 912, 284)]
    assert '一' not in Navigator.park_grid(labels)
    labels.append(label('ReGLOSS', 670, 130))
    assert Navigator.park_grid(labels)['一'] == (1034, 207)
    assert not Navigator.park_role_selected([label('轟', 412, 545)], '一')
    assert Navigator.park_role_selected([label('轟', 412, 545), label('ReGLOSS', 411, 518)], '一')

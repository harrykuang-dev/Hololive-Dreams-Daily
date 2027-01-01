from types import SimpleNamespace as NS

import pytest

from daily.capture import GameFrames
from daily.contracts import TaskConfig, TaskStatus
from daily.navigation import Navigator, EntryUnavailable
from daily import raft


def test_fresh_capture_requires_new_timestamp_and_valid_geometry():
    frames = GameFrames.__new__(GameFrames)
    calls = []
    def read(**kwargs):
        calls.append(kwargs)
        return NS(image=1, timestamp=2, rect=(0, 0, 1280, 720))
    frames.camera = NS(read=read)
    assert frames.read(fresh=True) == (1, 2)
    assert calls[0]['after'] > 0
    frames.camera.read = lambda **kw: None
    with pytest.raises(TimeoutError):
        frames.read()
    frames.camera.read = lambda **kw: NS(rect=(0, 0, 1000, 800))
    with pytest.raises(ValueError):
        frames.read()


def test_raft_requires_one_matching_portal():
    clicks = []
    nav = NS(observe=lambda: NS(scene='minigame_portal', image=1),
             text=lambda *a, **kw: [NS(box=(250, 480, 100, 40))],
             inputs=NS(click=lambda x, y: clicks.append((x, y)), pause=lambda _: None),
             vision=NS(find_all=lambda *a, **kw: []))
    nav.choose_minigame = Navigator.choose_minigame.__get__(nav)
    with pytest.raises(EntryUnavailable):
        Navigator.open_raft_portal(nav)
    assert not clicks
    nav.vision.find_all = lambda *a, **kw: [NS(box=(200, 580, 200, 40))]
    Navigator.open_raft_portal(nav)
    assert clicks == [(300, 600)]


def test_raft_analysis_does_not_count_as_play(tmp_path, monkeypatch):
    for name in ('runtime/modules/python.exe', 'upstream/holodori/components/puka_puka/pilot.py'):
        path = tmp_path/name
        path.parent.mkdir(parents=True)
        path.touch()
    nav = NS(open_raft_portal=lambda: None, recording=NS(hwnd=123), inputs=NS(check=lambda: None))
    def run(config, on_ready, **kwargs):
        assert on_ready({'hwnd': 123}) == {'hwnd': 123}
        with pytest.raises(raft.WorkerError):
            on_ready({'hwnd': 124})
        return NS(evidence={'summary':'A1'}, completed=0)
    monkeypatch.setattr(raft, 'WorkerSupervisor', lambda *a, **kw: NS(run=run))
    result = raft.run_raft(nav, tmp_path, tmp_path, TaskConfig('puka_puka', entry_only=True), None)
    assert result.status == TaskStatus.ENTRY_VERIFIED
    assert result.completed_rounds == 0
    assert 'A1' in result.reason


def test_english_portal_uses_only_calibrated_controls():
    import numpy as np
    from pathlib import Path
    from daily.vision import Vision
    vision = Vision(Path(__file__).resolve().parents[1] / 'resource')
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    for key in ('portal_en', 'portal_go_en', 'home_games_dxgi'):
        x, y, w, h = vision.anchors[key]['roi']
        frame[y:y+h, x:x+w] = vision.images[key]
    assert vision.scene(frame) == 'minigame_portal'
    assert vision.match(frame, 'home_games_button')
    assert len(vision.find_all(frame, 'portal_go', roi=(520, 570, 240, 85))) == 1
    assert not vision.find_all(frame, 'portal_go', roi=(50, 570, 240, 85))


@pytest.mark.parametrize('readings', [('×20', '×2'), ('×',), ('20',), ('×0',)])
def test_raft_cost_rejects_uncertain_readings(readings):
    data = iter(readings)
    nav = NS(capture_frame=lambda: object(), text=lambda *a, **k: [NS(text=next(data))])
    with pytest.raises(raft.ResourceUnavailable):
        raft.read_cost(nav, 'challenge_continue')


@pytest.mark.parametrize('phase', ['challenge_continue', 'challenge_low_energy'])
def test_raft_budget_is_cumulative_and_checked_before_start(tmp_path, monkeypatch, phase):
    for name in ('runtime/modules/python.exe', 'upstream/holodori/components/puka_puka/pilot.py'):
        path = tmp_path/name
        path.parent.mkdir(parents=True)
        path.touch()
    nav = NS(open_raft_portal=lambda: None, recording=NS(hwnd=123, mark=lambda *a, **kw: None),
             inputs=NS(check=lambda: None), capture_frame=lambda: object(),
             text=lambda *a, **kw: [NS(text='×20')])
    starts = []
    def run(config, on_ready, **kwargs):
        assert config.rounds == 1
        on_ready({'hwnd': 123, 'phase': phase})
        starts.append(True)
        return NS(completed=1)
    monkeypatch.setattr(raft, 'WorkerSupervisor', lambda *a, **kw: NS(run=run))
    result = raft.run_raft(nav, tmp_path, tmp_path, TaskConfig('puka_puka', rounds=2, resource_budget=39),
                           lambda result: None)
    assert starts == ([True] if phase == 'challenge_continue' else [])
    assert result.status == TaskStatus.SKIPPED and result.completed_rounds == len(starts)
    if phase == 'challenge_low_energy':
        assert '能量不足' in result.reason


@pytest.mark.parametrize('mismatch', ['missing', 'swapped', 'duplicate', 'multi', None])
def test_raft_exit_requires_the_right_hand_exit_and_left_hand_stage(mismatch):
    labels = [('要繼續遊玩嗎？', 640, 180), ('下一關卡', 493, 452), ('退出', 786, 418), ('遊戲', 786, 450)]
    if mismatch == 'missing':
        labels.pop()
    elif mismatch == 'swapped':
        labels[2] = ('退出', 493, 418)
    elif mismatch == 'duplicate':
        labels.append(labels[2])
    elif mismatch == 'multi':
        labels[1] = ('再玩一次', 493, 452)
    nav = NS(text=lambda *a: [NS(text=s, box=(x-10, y-10, 20, 20)) for s, x, y in labels])
    assert Navigator.replay_exit(nav, object()) == (('raft_continue', (786, 418)) if mismatch is None else None)


def test_multi_replay_exit_requires_both_labels_and_the_matching_heading():
    labels = [('要繼續遊玩嗎？', 640, 160), ('再玩一次', 493, 417), ('相同遊戲', 493, 450),
              ('退出', 786, 418), ('遊戲', 786, 450)]
    nav = NS(text=lambda *a: [NS(text=s, box=(x-10, y-10, 20, 20)) for s, x, y in labels])
    assert Navigator.replay_exit(nav, object()) == ('multi_replay', (786, 418))
    labels.pop(2)
    assert Navigator.replay_exit(nav, object()) is None


@pytest.mark.parametrize('initial', [0, 1, 2])
def test_portal_waits_only_for_missing_go_during_slide(initial):
    clicks, pauses = [], []
    portal = NS(scene='minigame_portal', image=1)
    button = NS(box=(559, 580, 164, 57))
    nav = NS(observe=lambda: portal, text=lambda *a, **kw: [NS(box=(580, 490, 120, 40))],
             inputs=NS(click=lambda *xy: clicks.append(xy), pause=pauses.append),
             vision=NS(match=lambda *a: None,
                       find_all=lambda *a, **kw: [button] * (1 if pauses else initial)))
    if initial == 2:
        with pytest.raises(EntryUnavailable):
            Navigator.choose_minigame(nav, portal, '^蹦蹦大跳繩$')
        assert not clicks and not pauses
    else:
        Navigator.choose_minigame(nav, portal, '^蹦蹦大跳繩$')
        assert clicks == [(641, 608)]
        assert pauses == ([] if initial else [.15])

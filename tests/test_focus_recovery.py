from types import SimpleNamespace
import time

import numpy as np
import pytest

from daily import navigation, window_capture
from daily.inputs import Cancelled, InputFailure
from daily.navigation import Navigator, NavigationError
from daily.recording import FrameRecording
from daily.capture import GameFrames


def test_wait_until_idle_then_require_new_recorded_frame(monkeypatch):
    state = dict(now=0, active=False, requests=[])
    def activate(hwnd):
        state['requests'].append((hwnd, state['now']))
        state['active'] = True
    monkeypatch.setattr(time, 'monotonic', lambda: state['now'])
    monkeypatch.setattr(time, 'sleep', lambda delay: state.update(now=state['now'] + delay))
    monkeypatch.setattr(window_capture, 'game_pid', lambda hwnd: 12)
    monkeypatch.setattr(window_capture, 'idle_seconds', lambda: state['now'])
    monkeypatch.setattr(window_capture, 'game_in_foreground', lambda hwnd: state['active'])
    monkeypatch.setattr(window_capture, 'request_game_foreground', activate)
    recording = SimpleNamespace(hwnd=5, check=lambda: dict(focus_epoch=3,
                                game_frame_at=state['now'] if state['now'] > 4 else 0))
    assert window_capture.recover_foreground(recording, 12, lambda: False, None) == 3
    assert len(state['requests']) == 1 and state['requests'][0][1] >= 3 and state['now'] > 4
    with pytest.raises(Cancelled):
        window_capture.recover_foreground(recording, 12, lambda: True, None)
    with pytest.raises(InputFailure):
        window_capture.recover_foreground(recording, 99, lambda: False, None)


def test_background_is_black_and_resumes_fresh(tmp_path):
    frames = GameFrames.__new__(GameFrames)
    calls = []
    def read(*, fresh):
        calls.append(fresh)
        return np.ones((720, 1280, 3), np.uint8), time.monotonic()
    frames.read = read
    checks = iter([False, False, True, True, True, False])
    rec = FrameRecording(frames, tmp_path, 'black', check_window=lambda: next(checks))
    assert not rec._capture().any() and not rec._capture().any() and not calls
    assert rec._capture().any() and calls == [True]
    assert not rec._capture().any() and rec.focus_epoch == 2


def test_discard_interrupted_frame_and_reject_changed_target():
    nav = Navigator.__new__(Navigator)
    nav._restores = 0
    nav.inputs = SimpleNamespace(check=lambda: None)
    def read():
        if not nav._restores:
            nav._restores += 1
            return 'old', 1
        return 'new', 2
    nav._read_frame = read
    assert nav._screencap() == ('new', 2)
    nav._resume_image = np.zeros((720, 1280, 3), np.uint8)
    nav.vision = SimpleNamespace(normalize=lambda img: img, scene=lambda img: 'home')
    nav.capture_frame = lambda: SimpleNamespace(image=np.full_like(nav._resume_image, 255))
    with pytest.raises(NavigationError):
        nav._validate_resume(400, 500)


def test_lost_during_hold_releases_before_recovery(monkeypatch):
    nav = Navigator.__new__(Navigator)
    order = []
    nav.recording = SimpleNamespace(hwnd=5, check=lambda: {}, mark=lambda *a, **k: None)
    nav.inputs = SimpleNamespace(held={1}, release_all=lambda: order.append('release'), stopping=lambda: False)
    nav._game_pid, nav._placement, nav._restores, nav._last_capture = 12, None, 0, None
    monkeypatch.setattr(navigation, 'game_in_foreground', lambda hwnd: False)
    monkeypatch.setattr(navigation, 'recover_foreground', lambda *args: order.append('resume') or 1)
    with pytest.raises(NavigationError):
        nav._check_game()
    assert order == ['release', 'resume']


@pytest.mark.parametrize('kind', ['working', 'completed', 'assignment', 'unknown', 'summary'])
def test_startup_leaves_only_verified_work_board(monkeypatch, kind):
    from daily.holowork import HoloWorkRunner
    nav = Navigator.__new__(Navigator)
    nav.observe = lambda: SimpleNamespace(scene='holowork')
    monkeypatch.setattr(HoloWorkRunner, 'read', lambda *args: SimpleNamespace(kind=kind))
    nav.leave_menu = lambda scene, targets: (scene, targets)
    if kind in {'working', 'completed'}:
        assert nav.wait_for({'home'}, startup=True) == ('holowork', {'home'})
    else:
        with pytest.raises(NavigationError):
            nav.wait_for({'home'}, startup=True)

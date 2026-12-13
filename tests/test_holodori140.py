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
             inputs=NS(click=lambda x, y: clicks.append((x, y))),
             vision=NS(find_all=lambda *a, **kw: []))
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
        return NS(evidence={'summary':'A1'}, completed=1)
    monkeypatch.setattr(raft, 'WorkerSupervisor', lambda *a, **kw: NS(run=run))
    result = raft.run_raft(nav, tmp_path, tmp_path, TaskConfig('puka_puka', entry_only=True), None)
    assert result.status == TaskStatus.ENTRY_VERIFIED
    assert result.completed_rounds == 0
    assert 'A1' in result.reason

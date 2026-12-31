import _winapi
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import daily.watchdog_launcher as watchdog_launcher
from daily.watchdog_launcher import (
    CREATE_FLAGS,
    DesktopWatchdogLauncher,
    WatchdogProcess,
    session_directory,
)


JOB_ONE = 'a' * 32
JOB_TWO = 'b' * 32


class FakeFunction:
    def __init__(self, action):
        self.action = action
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self.action(*args)


class FakeListener:
    def __init__(self, address, family=None, authkey=None):
        self.address = address
        self.family = family
        self.authkey = authkey
        self.closed = False

    def accept(self):
        raise EOFError('listener stopped')

    def close(self):
        self.closed = True


def make_python_tree(tmp_path):
    real_dir = tmp_path / 'venv-real' / 'Scripts'
    nested_dir = real_dir / 'nested'
    nested_dir.mkdir(parents=True)
    real_python = real_dir / 'python.exe'
    real_python.write_text('', encoding='utf-8')
    other_dir = tmp_path / 'other-venv' / 'Scripts'
    other_dir.mkdir(parents=True)
    other_python = other_dir / 'python.exe'
    other_python.write_text('', encoding='utf-8')
    junction_dir = tmp_path / 'venv-junction'
    _winapi.CreateJunction(str(real_dir), str(junction_dir))
    return real_python, junction_dir, other_python


def write_job_config(root, job_id, *, parent_pid=4242, parent_creation=987654):
    directory = session_directory(root.resolve()) / job_id
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        'job_id': job_id,
        'parent_pid': parent_pid,
        'parent_creation': parent_creation,
        'input_protocol': 1,
    }
    (directory / 'config.json').write_text(json.dumps(payload), encoding='utf-8')
    return directory


def make_launcher(monkeypatch, root, python):
    monkeypatch.setattr(watchdog_launcher, 'Listener', FakeListener)
    launcher = DesktopWatchdogLauncher(root, python)
    launcher.worker.join(timeout=2)
    return launcher


def test_create_flags_include_above_normal_priority_class():
    assert CREATE_FLAGS & 0x00008000 == 0x00008000
    assert CREATE_FLAGS & 0x01000000 == 0x01000000
    assert CREATE_FLAGS & 0x08000000 == 0x08000000


def test_watchdog_process_accepts_equivalent_paths_and_rejects_mismatches(tmp_path, monkeypatch):
    real_python, junction_dir, other_python = make_python_tree(tmp_path)
    try:
        closed_handles = []
        state = {'creation': 111222, 'image': str(junction_dir / 'python.exe')}
        backend = SimpleNamespace(
            open_signal_process=lambda pid: f'handle-{pid}',
            creation_time=lambda handle: state['creation'],
            image_path=lambda handle: state['image'],
            close_handle=lambda handle: closed_handles.append(handle),
            is_running=lambda handle: True,
            kernel=SimpleNamespace(GetExitCodeProcess=FakeFunction(lambda handle, code_ptr: 1)),
        )
        monkeypatch.setattr(watchdog_launcher, 'WindowsProcessBackend', lambda: backend)
        monkeypatch.chdir(tmp_path)

        non_resolved = real_python.parent / 'nested' / '..' / 'python.exe'
        relative_python = Path('venv-real') / 'Scripts' / 'python.exe'

        for candidate in (real_python.resolve(), non_resolved, relative_python, junction_dir / 'python.exe'):
            process = WatchdogProcess(77, 111222, candidate)
            assert process.poll() is None
            process.close()

        assert closed_handles == ['handle-77'] * 4

        closed_handles.clear()
        state['image'] = str(other_python)
        with pytest.raises(RuntimeError, match='身分不符'):
            WatchdogProcess(88, 111222, real_python)
        assert closed_handles == ['handle-88']

        closed_handles.clear()
        state['image'] = str(real_python)
        with pytest.raises(RuntimeError, match='身分不符'):
            WatchdogProcess(99, 999999, real_python)
        assert closed_handles == ['handle-99']
    finally:
        junction_dir.rmdir()


@pytest.mark.parametrize(
    'invalid_job_id',
    ['', 'a' * 31, 'a' * 33, 'A' * 32, 'g' * 32, '../' + 'a' * 29],
)
def test_desktop_launcher_rejects_invalid_job_id(tmp_path, monkeypatch, invalid_job_id):
    real_python, junction_dir, _ = make_python_tree(tmp_path)
    launcher = make_launcher(monkeypatch, tmp_path, real_python)
    spawned = []
    monkeypatch.setattr(watchdog_launcher.subprocess, 'Popen', lambda *args, **kwargs: spawned.append(args))
    try:
        with pytest.raises(ValueError, match='Invalid watchdog job id'):
            launcher.start_worker(invalid_job_id)
        assert not spawned
    finally:
        launcher.close()
        junction_dir.rmdir()


def test_desktop_launcher_resolves_equivalent_owner_paths(tmp_path, monkeypatch):
    real_python, junction_dir, _ = make_python_tree(tmp_path)
    root = tmp_path / 'workspace'
    root.mkdir()
    write_job_config(root, JOB_ONE)
    write_job_config(root, JOB_TWO)

    parent_closed = []
    owner = {'image': str(junction_dir / 'python.exe')}

    def fake_parent(pid, *, expected_creation):
        assert pid == 4242
        assert expected_creation == 987654
        return SimpleNamespace(
            handle='parent-handle',
            backend=SimpleNamespace(image_path=lambda handle: owner['image']),
            close=lambda: parent_closed.append('closed'),
        )

    spawned = []

    def fake_popen(command, **kwargs):
        spawned.append((command, kwargs))
        return SimpleNamespace(pid=31337, poll=lambda: 0)

    monkeypatch.setattr(watchdog_launcher, 'ParentProcess', fake_parent)
    monkeypatch.setattr(watchdog_launcher.subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(watchdog_launcher, 'process_creation_time', lambda pid: 777888)

    non_resolved_launcher_python = real_python.parent / 'nested' / '..' / 'python.exe'
    launcher = make_launcher(monkeypatch, root, non_resolved_launcher_python)
    try:
        result_one = launcher.start_worker(JOB_ONE)
        assert result_one == {'pid': 31337, 'creation': 777888}

        owner['image'] = str(real_python.parent / 'nested' / '..' / 'python.exe')
        result_two = launcher.start_worker(JOB_TWO)
        assert result_two == {'pid': 31337, 'creation': 777888}

        assert len(spawned) == 2
        assert Path(spawned[0][0][0]).resolve() == real_python.resolve()
        assert spawned[0][1]['creationflags'] == CREATE_FLAGS
        assert parent_closed == ['closed', 'closed']
    finally:
        launcher.close()
        junction_dir.rmdir()


def test_desktop_launcher_rejects_active_child_until_exited(tmp_path, monkeypatch):
    real_python, junction_dir, _ = make_python_tree(tmp_path)
    root = tmp_path / 'workspace'
    root.mkdir()
    write_job_config(root, JOB_ONE)
    write_job_config(root, JOB_TWO)

    monkeypatch.setattr(
        watchdog_launcher,
        'ParentProcess',
        lambda pid, *, expected_creation: SimpleNamespace(
            handle='parent-handle',
            backend=SimpleNamespace(image_path=lambda handle: str(real_python)),
            close=lambda: None,
        ),
    )
    child_state = {'returncode': None, 'next_pid': 5000}

    def fake_popen(command, **kwargs):
        child_state['next_pid'] += 1
        pid = child_state['next_pid']
        return SimpleNamespace(pid=pid, poll=lambda: child_state['returncode'])

    monkeypatch.setattr(watchdog_launcher.subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(watchdog_launcher, 'process_creation_time', lambda pid: pid * 10)

    launcher = make_launcher(monkeypatch, root, real_python)
    try:
        first = launcher.start_worker(JOB_ONE)
        assert first == {'pid': 5001, 'creation': 50010}

        with pytest.raises(RuntimeError, match='執行中'):
            launcher.start_worker(JOB_TWO)
        assert list(launcher.children) == [JOB_ONE]

        child_state['returncode'] = 0
        second = launcher.start_worker(JOB_TWO)
        assert second == {'pid': 5002, 'creation': 50020}
        assert list(launcher.children) == [JOB_TWO]
    finally:
        launcher.close()
        junction_dir.rmdir()


def test_desktop_launcher_rejects_owner_mismatch_without_spawning(tmp_path, monkeypatch):
    real_python, junction_dir, other_python = make_python_tree(tmp_path)
    root = tmp_path / 'workspace'
    root.mkdir()
    write_job_config(root, JOB_ONE)

    parent_closed = []
    monkeypatch.setattr(
        watchdog_launcher,
        'ParentProcess',
        lambda pid, *, expected_creation: SimpleNamespace(
            handle='parent-handle',
            backend=SimpleNamespace(image_path=lambda handle: str(other_python)),
            close=lambda: parent_closed.append('closed'),
        ),
    )
    spawned = []
    monkeypatch.setattr(watchdog_launcher.subprocess, 'Popen', lambda *args, **kwargs: spawned.append(args))

    launcher = make_launcher(monkeypatch, root, real_python)
    try:
        with pytest.raises(ValueError, match='Unexpected watchdog request owner'):
            launcher.start_worker(JOB_ONE)
        assert not spawned
        assert parent_closed == ['closed']
    finally:
        launcher.close()
        junction_dir.rmdir()


def test_scheduled_launcher_keeps_watchdog_in_task_scheduler_job():
    pid = watchdog_launcher.os.getpid()
    assert watchdog_launcher.watchdog_flags(pid) == CREATE_FLAGS & ~0x01000000
    assert watchdog_launcher.watchdog_flags(pid + 1) == CREATE_FLAGS

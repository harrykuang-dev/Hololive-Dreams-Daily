from types import SimpleNamespace

import numpy as np
import pytest

import daily.capture as capture
from daily.capture import NavigationFrames, worker_capture


class FakeChildConnection:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeParentConnection:
    def __init__(self, *, on_send=None, on_poll=None, on_recv=None, close_error=None):
        self._on_send = on_send
        self._on_poll = on_poll
        self._on_recv = on_recv
        self._close_error = close_error
        self.sent = []
        self.poll_timeouts = []
        self.closed = False

    def send(self, value):
        self.sent.append(value)
        if self._on_send is not None:
            self._on_send(value)

    def poll(self, timeout):
        self.poll_timeouts.append(timeout)
        if self._on_poll is not None:
            return self._on_poll(timeout)
        return True

    def recv(self):
        if self._on_recv is not None:
            return self._on_recv()
        return np.zeros((720, 1280, 3), dtype=np.uint8), 1.0

    def close(self):
        self.closed = True
        if self._close_error is not None:
            raise self._close_error


class FakeProcess:
    def __init__(self, *, target=None, args=(), daemon=False, hang_until_terminate=False, close_error=None):
        self.target = target
        self.args = args
        self.daemon = daemon
        self._hang_until_terminate = hang_until_terminate
        self._close_error = close_error
        self.started = False
        self.alive = False
        self.terminated = False
        self.closed = False
        self.join_timeouts = []

    def start(self):
        self.started = True
        self.alive = True

    def join(self, timeout=None):
        self.join_timeouts.append(timeout)
        if not self._hang_until_terminate or self.terminated:
            self.alive = False

    def is_alive(self):
        return self.alive

    def terminate(self):
        self.terminated = True

    def close(self):
        self.closed = True
        if self._close_error is not None:
            raise self._close_error


class FakeSpawnHarness:
    def __init__(self, worker_specs):
        self._specs = list(worker_specs)
        self._pending = None
        self.workers = []

    def get_context(self, method):
        assert method == 'spawn'
        return self

    def Pipe(self):
        spec = self._specs.pop(0)
        parent = FakeParentConnection(
            on_send=spec.get('on_send'),
            on_poll=spec.get('on_poll'),
            on_recv=spec.get('on_recv'),
            close_error=spec.get('conn_close_error'),
        )
        child = FakeChildConnection()
        self._pending = (spec, parent, child)
        return parent, child

    def Process(self, *, target, args, daemon):
        spec, parent, child = self._pending
        process = FakeProcess(
            target=target,
            args=args,
            daemon=daemon,
            hang_until_terminate=spec.get('hang_until_terminate', False),
            close_error=spec.get('proc_close_error'),
        )
        self.workers.append((parent, child, process))
        return process


def test_navigation_frames_initializes_empty_handles():
    frames = NavigationFrames(101)
    assert frames.hwnd == 101
    assert frames.connection is None
    assert frames.process is None


def test_navigation_frames_cleans_up_and_respawns_after_child_error_string(monkeypatch):
    expected_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    harness = FakeSpawnHarness([
        {'on_recv': lambda: 'DXGI 未取得有效畫面'},
        {'on_recv': lambda: (expected_frame, 12.5)},
    ])
    monkeypatch.setattr(capture.multiprocessing, 'get_context', harness.get_context)
    frames = NavigationFrames(202)
    with pytest.raises(RuntimeError, match='DXGI 未取得有效畫面'):
        frames.read()
    assert frames.connection is None
    assert frames.process is None
    parent1, child1, proc1 = harness.workers[0]
    assert parent1.closed is True
    assert child1.closed is True
    assert proc1.join_timeouts == [2]
    assert proc1.terminated is False
    assert proc1.closed is True
    image, stamp = frames.read()
    assert image is expected_frame
    assert stamp == 12.5
    assert len(harness.workers) == 2
    assert frames.process is harness.workers[1][2]
    frames.close()
    assert frames.connection is None
    assert frames.process is None


def test_navigation_frames_cleans_up_and_respawns_after_timeout(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(capture.time, 'monotonic', lambda: clock[0])

    def advance_without_ready(timeout):
        clock[0] += 2.5
        return False

    expected_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    harness = FakeSpawnHarness([
        {'on_poll': advance_without_ready, 'hang_until_terminate': True},
        {'on_recv': lambda: (expected_frame, 25.0)},
    ])
    monkeypatch.setattr(capture.multiprocessing, 'get_context', harness.get_context)
    frames = NavigationFrames(303)
    with pytest.raises(TimeoutError, match='DXGI navigation capture timed out'):
        frames.read()
    assert frames.connection is None
    assert frames.process is None
    parent1, child1, proc1 = harness.workers[0]
    assert parent1.closed is True
    assert child1.closed is True
    assert proc1.terminated is True
    assert proc1.join_timeouts == [2, 2]
    assert proc1.closed is True
    image, stamp = frames.read()
    assert image is expected_frame
    assert stamp == 25.0
    assert len(harness.workers) == 2
    frames.close()


def test_navigation_frames_cleans_up_and_respawns_after_interrupted_poll(monkeypatch):
    stop_flag = [False]

    def stop_during_poll(timeout):
        stop_flag[0] = True
        return False

    expected_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    harness = FakeSpawnHarness([
        {'on_poll': stop_during_poll, 'hang_until_terminate': True},
        {'on_recv': lambda: (expected_frame, 33.0)},
    ])
    monkeypatch.setattr(capture.multiprocessing, 'get_context', harness.get_context)
    frames = NavigationFrames(404)
    with pytest.raises(InterruptedError):
        frames.read(stopping=lambda: stop_flag[0])
    assert frames.connection is None
    assert frames.process is None
    parent1, _, proc1 = harness.workers[0]
    assert parent1.closed is True
    assert proc1.terminated is True
    assert proc1.join_timeouts == [2, 2]
    assert proc1.closed is True
    stop_flag[0] = False
    image, stamp = frames.read(stopping=lambda: stop_flag[0])
    assert image is expected_frame
    assert stamp == 33.0
    assert len(harness.workers) == 2
    stop_flag[0] = True
    with pytest.raises(InterruptedError):
        frames.read(stopping=lambda: stop_flag[0])
    assert frames.connection is None
    assert frames.process is None
    parent2, _, proc2 = harness.workers[1]
    assert parent2.closed is True
    assert proc2.closed is True


@pytest.mark.parametrize('stage,error_type', [
    ('send', BrokenPipeError),
    ('send', EOFError),
    ('send', OSError),
    ('poll', BrokenPipeError),
    ('poll', OSError),
    ('recv', BrokenPipeError),
    ('recv', EOFError),
    ('recv', OSError),
])
def test_navigation_frames_cleans_up_and_respawns_after_pipe_errors(monkeypatch, stage, error_type):
    def fail(*args):
        raise error_type('pipe disconnected')

    first_spec = {f'on_{stage}': fail}
    expected_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    harness = FakeSpawnHarness([
        first_spec,
        {'on_recv': lambda: (expected_frame, 44.0)},
    ])
    monkeypatch.setattr(capture.multiprocessing, 'get_context', harness.get_context)
    frames = NavigationFrames(505)
    with pytest.raises(error_type):
        frames.read()
    assert frames.connection is None
    assert frames.process is None
    parent1, _, proc1 = harness.workers[0]
    assert parent1.closed is True
    assert proc1.closed is True
    image, stamp = frames.read()
    assert image is expected_frame
    assert stamp == 44.0
    assert len(harness.workers) == 2
    frames.close()


def test_navigation_frames_close_handles_already_closed_pipe_and_resets_on_error():
    frames = NavigationFrames(606)
    connection = FakeParentConnection(close_error=OSError('already closed'))
    process = FakeProcess(hang_until_terminate=True)
    process.start()
    frames.connection = connection
    frames.process = process
    frames.close()
    assert frames.connection is None
    assert frames.process is None
    assert connection.closed is True
    assert process.terminated is True
    assert process.join_timeouts == [2, 2]
    assert process.closed is True

    failing_connection = FakeParentConnection()
    failing_process = FakeProcess(close_error=ValueError('process still running'))
    failing_process.start()
    frames.connection = failing_connection
    frames.process = failing_process
    with pytest.raises(ValueError, match='process still running'):
        frames.close()
    assert frames.connection is None
    assert frames.process is None
    assert failing_connection.closed is True


def test_worker_capture_closes_and_restores_nav_frames():
    closed_calls = []
    frames = SimpleNamespace(close=lambda: closed_calls.append(True))
    nav = SimpleNamespace(frames=frames)
    with worker_capture(nav):
        assert nav.frames is None
        assert closed_calls == [True]
    assert nav.frames is frames

    with pytest.raises(RuntimeError, match='worker failure'):
        with worker_capture(nav):
            assert nav.frames is None
            raise RuntimeError('worker failure')
    assert nav.frames is frames
    assert closed_calls == [True, True]

    empty_nav = SimpleNamespace()
    with worker_capture(empty_nav):
        assert not hasattr(empty_nav, 'frames')

    none_nav = SimpleNamespace(frames=None)
    with worker_capture(none_nav):
        assert none_nav.frames is None
    assert none_nav.frames is None

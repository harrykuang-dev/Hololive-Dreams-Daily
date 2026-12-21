import pytest

from daily.game_process import GameProcess, GameProcessError


class FakeBackend:
    def __init__(self):
        self.pid = 999999
        self.image = r'D:\Games\hololive-Dreams.exe'
        self.running = True
        self.events = []

    def pid_for_window(self, hwnd): return self.pid
    def open_signal_process(self, pid):
        self.events.append(('open_signal', pid))
        return 'retained-process-object'
    def image_path(self, handle): return self.image
    def is_running(self, handle): return self.running
    def close_handle(self, handle): self.events.append(('close', handle))


def test_binding_uses_read_only_handle_and_closes_cleanly():
    backend = FakeBackend()
    game = GameProcess(123, backend=backend)
    assert backend.events == [('open_signal', 999999)]
    game.close()
    assert backend.events == [('open_signal', 999999), ('close', 'retained-process-object')]


@pytest.mark.parametrize('image', [r'D:\Other\python.exe', r'D:\Other\hololive-Dreams.exe.backup'])
def test_unrelated_executable_is_never_terminated(image):
    backend = FakeBackend()
    backend.image = image
    with pytest.raises(GameProcessError, match='not hololive'):
        GameProcess(123, backend=backend)
    assert not any(kind == 'terminate' for kind, _ in backend.events)
    assert backend.events[-1][0] == 'close'


def test_changed_pid_fails_before_acquiring_shutdown_handle():
    backend = FakeBackend()
    with pytest.raises(GameProcessError, match='identity'):
        GameProcess(123, expected_pid=888888, backend=backend)
    assert not backend.events


def test_changed_executable_path_releases_handle_without_shutdown():
    backend = FakeBackend()
    with pytest.raises(GameProcessError, match='identity'):
        GameProcess(123, expected_image=r'D:\Different\hololive-Dreams.exe', backend=backend)
    assert backend.events == [('open_signal', 999999), ('close', 'retained-process-object')]


def test_window_reuse_during_binding_is_rejected():
    backend = FakeBackend()
    pids = iter([999999, 888888])
    backend.pid_for_window = lambda hwnd: next(pids)
    with pytest.raises(GameProcessError, match='window identity'):
        GameProcess(123, backend=backend)
    assert backend.events == [('open_signal', 999999), ('close', 'retained-process-object')]


def test_failed_executable_query_releases_handle_without_terminating():
    backend = FakeBackend()
    def fail(handle): raise GameProcessError('query failed')
    backend.image_path = fail
    with pytest.raises(GameProcessError, match='query'):
        GameProcess(123, backend=backend)
    assert backend.events == [('open_signal', 999999), ('close', 'retained-process-object')]

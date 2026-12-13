"""A separate client capture for each process, with monotonic freshness checks."""
from contextlib import contextmanager
from pathlib import Path
import sys
import time


class GameFrames:
    def __init__(self, hwnd, fps=30):
        root = Path(__file__).resolve().parents[1] / 'upstream/holodori'
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from holodori.capture import ClientCapture
        self.camera = ClientCapture(hwnd, target_fps=fps)

    def read(self, *, fresh=False, stopping=lambda: False):
        packet = self.camera.read(after=time.monotonic() if fresh else None,
                                  timeout=2, stop_requested=stopping)
        if packet is None:
            raise TimeoutError('DXGI 未取得有效畫面')
        _, _, width, height = packet.rect
        if abs(width * 9 - height * 16) > 16:
            raise ValueError('遊戲客戶區須為 16:9')
        return packet.image, packet.timestamp

    def close(self):
        self.camera.close()


def _serve(connection, hwnd):
    from .vision import Vision
    with connection:
        source = GameFrames(hwnd)
        try:
            while connection.recv():
                image, stamp = source.read(fresh=True)
                connection.send((Vision.normalize(image), stamp))
        except (BrokenPipeError, EOFError):
            pass
        except Exception as error:
            connection.send(str(error))
        finally:
            source.close()


@contextmanager
def worker_capture(nav):
    frames = getattr(nav, 'frames', None)
    if frames is None:
        yield
        return
    frames.close()
    nav.frames = None
    try:
        yield
    finally:
        nav.frames = frames


class NavigationFrames:
    """DXGI only permits one duplication per output per process. Maa can own one."""
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.process = None

    def read(self, *, fresh=True, stopping=lambda: False):
        import multiprocessing
        if stopping():
            raise InterruptedError()
        if self.process is None:
            ctx = multiprocessing.get_context('spawn')
            self.connection, child = ctx.Pipe()
            process = ctx.Process(target=_serve, args=(child, self.hwnd), daemon=True)
            try:
                process.start()
                self.process = process
            finally:
                child.close()
        self.connection.send(True)
        deadline = time.monotonic() + 6
        while not self.connection.poll(.05):
            if stopping():
                raise InterruptedError()
            if time.monotonic() > deadline:
                raise TimeoutError('DXGI navigation capture timed out')
        response = self.connection.recv()
        if isinstance(response, str):
            raise RuntimeError(response)
        return response

    def close(self):
        if self.process is None:
            return
        self.connection.close()
        self.process.join(2)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(2)
        self.process.close()
        self.process = None

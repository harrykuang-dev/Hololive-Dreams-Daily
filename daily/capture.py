from contextlib import contextmanager
import multiprocessing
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
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.connection = None
        self.process = None

    def read(self, *, fresh=True, stopping=lambda: False):
        if stopping():
            self.close()
            raise InterruptedError()
        if self.process is None or self.connection is None:
            self.close()
            context = multiprocessing.get_context('spawn')
            connection, child = context.Pipe()
            process = context.Process(target=_serve, args=(child, self.hwnd), daemon=True)
            try:
                process.start()
            except BaseException:
                try:
                    connection.close()
                except OSError:
                    pass
                raise
            finally:
                try:
                    child.close()
                except OSError:
                    pass
            self.connection = connection
            self.process = process
        try:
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
        except BaseException:
            self.close()
            raise

    def close(self):
        connection = self.connection
        self.connection = None
        process = self.process
        try:
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass
        finally:
            try:
                if process is not None:
                    process.join(2)
                    if process.is_alive():
                        process.terminate()
                        process.join(2)
                    process.close()
            finally:
                self.process = None

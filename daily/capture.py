"""A separate client capture for each process, with monotonic freshness checks."""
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

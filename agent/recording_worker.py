"""Read-only DXGI capture, isolated from the custom action IPC channel."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from daily.capture import GameFrames
from daily.recording import FrameRecording, RecordingError
from daily.processes import parent_alive, publish_status
from daily.window_capture import game_in_foreground


def run(config_path):
    config = json.loads(config_path.read_text(encoding='utf-8'))
    directory = config_path.parent
    recording = capture = None

    def status(state, **details):
        path = directory / 'status.json'
        publish_status(path, {'job_id': config['job_id'], 'state': state,
                              'updated_monotonic': time.monotonic(), **details})

    try:
        def check_window():
            return game_in_foreground(config['hwnd'])

        if not check_window():
            raise RecordingError('遊戲視窗不在前景，未啟動錄影')
        capture = GameFrames(config["hwnd"], fps=10)
        recording = FrameRecording(capture, directory, 'game', check_window=check_window)
        recording.start()
        deadline = time.monotonic() + 7200
        while not (directory / 'stop').exists():
            recording.check()
            if not parent_alive(config['parent_pid']):
                raise RecordingError('主程序已結束，停止錄影')
            if time.monotonic() >= deadline:
                raise RecordingError('錄影已達兩小時上限')
            status('ready', paths=recording.paths(), frames=recording.frames,
                   focus_paused=recording.focus_paused, focus_epoch=recording.focus_epoch,
                   game_frame_at=recording.game_frame_at)
            time.sleep(.1)
        recording.stop()
        status('complete', paths=recording.paths(), frames=recording.frames)
        return 0
    except Exception as error:
        if recording is not None:
            try:
                recording.stop()
            except Exception:
                pass
        status('failed', error=f'{type(error).__name__}: {error}')
        return 1
    finally:
        if capture is not None:
            capture.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, required=True)
    raise SystemExit(run(parser.parse_args().config))

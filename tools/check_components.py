"""Import one packaged feature without creating a game controller."""
import json
from pathlib import Path
import sys

source = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(source), str(source.parents[1])]
from holodori.capture import ClientCapture
from holodori.settings import load_settings
import win32job

if source.name == 'puka_puka':
    from board_model import warmup_board_model
    from opening_book import get_book
    from solver import warmup_native_search
    from pilot import wait_menu, run
    from diagnostics import capture_and_inspect_live
    from win_window import GameWindow
    if not warmup_board_model() or not warmup_native_search() or get_book() is None:
        raise RuntimeError('Raft inference, CPU search or opening book not ready')
elif source.name == 'high_low':
    from auto_bot import close_game_capture, capture_game_window, auto_play_loop, detect_flip_terminal_state
    from flip_tracker import FlipTracker, evaluate_legacy_challenge, has_unstacked_pair
elif source.name == 'fishing':
    from auto_fishing import enable_dpi_awareness, run
else:
    raise ValueError(source.name)
print(json.dumps(dict(module=source.name, game_inputs=0, maa_loaded='maa' in sys.modules)))

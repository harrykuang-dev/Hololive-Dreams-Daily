"""Windows desktop entry point that owns the independent Live watchdog launcher."""
import json
from pathlib import Path
import tempfile
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from daily.watchdog_launcher import DesktopWatchdogLauncher


def reset_recording(root):
    for path in (root / 'config/instances').glob('*.json'):
        raw = path.read_bytes()
        if b'record_video' not in raw:
            continue
        config = json.loads(raw)
        options = config.get('ResourceOptionItems', {}).get('TraditionalChinese', [])
        changed = False
        for option in options:
            if option.get('name') == 'record_video' and option.get('index') != 0:
                option['index'] = 0
                changed = True
        if changed:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
                output.write(json.dumps(config, ensure_ascii=False, indent=2).encode('utf-8'))
            Path(output.name).replace(path)


def main():
    reset_recording(ROOT)
    python = Path(sys.executable).with_name('python.exe')
    launcher = DesktopWatchdogLauncher(ROOT, python)
    try:
        return subprocess.Popen([str(ROOT / 'MFAAvalonia.exe'), *sys.argv[1:]],
                                cwd=ROOT, env=launcher.environment()).wait()
    finally:
        launcher.close()


if __name__ == '__main__':
    raise SystemExit(main())

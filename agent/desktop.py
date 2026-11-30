"""Windows desktop entry point that owns the independent Live watchdog launcher."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from daily.watchdog_launcher import DesktopWatchdogLauncher


def main():
    python = Path(sys.executable).with_name('python.exe')
    launcher = DesktopWatchdogLauncher(ROOT, python)
    try:
        return subprocess.Popen([str(ROOT / 'MFAAvalonia.exe'), *sys.argv[1:]],
                                cwd=ROOT, env=launcher.environment()).wait()
    finally:
        launcher.close()


if __name__ == '__main__':
    raise SystemExit(main())

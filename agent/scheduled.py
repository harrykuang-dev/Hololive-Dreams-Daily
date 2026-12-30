import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from daily.contracts import TaskConfig
from daily.calendar import game_day, holowork_slot, work_round_key
from daily.settings import defaults, setting_node


def wait_until(target, clock=time.time, sleep=time.sleep):
    while (remaining := target - clock()) > 0:
        sleep(min(remaining, 15))


def queue(root, selected):
    if not selected:
        return [('connect', {})]
    config = json.loads((root / 'config/instances/default.json').read_text(encoding='utf-8-sig'))
    interface = json.loads((root / 'interface.json').read_text(encoding='utf-8'))
    result = [('connect', {})]
    seen = {'connect'}
    for row in config['TaskItems']:
        if row.get('default_check') is not True or row['name'] == 'connect':
            continue
        name = row['name']
        if name in seen:
            raise ValueError(name)
        seen.add(name)
        fields = defaults(name)
        values = {}
        for option in row['option']:
            key = option['name']
            spec = interface['option'][key]
            field = key.removeprefix(name + '_')
            if key != name + '_' + field or field not in fields or field in values:
                raise ValueError(key)
            if spec['type'] == 'input':
                values[field] = option['data'][field]
            else:
                index = option['index']
                if type(index) is not int or index < 0:
                    raise ValueError(key)
                node = spec['cases'][index]['pipeline_override'][setting_node(name, field)]
                values[field] = node['custom_action_param'][field]
        if fields.keys() != values.keys():
            raise ValueError(name)
        TaskConfig.parse(dict(task=name, **values))
        result.append((name, {setting_node(name, k): {'custom_action_param': {k: v}}
                              for k, v in values.items()}))
    return result


def game_window(find, launch, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + 180
    launched = False
    while clock() < deadline:
        matches = [w for w in find() if w.class_name == 'UnityWndClass' and w.window_name == 'hololive-Dreams']
        if len(matches) > 1:
            raise RuntimeError('Multiple game windows')
        if matches:
            return matches[0].hwnd
        if not launched:
            launch('steam://rungameid/4282500')
            launched = True
        sleep(1)
    raise TimeoutError('Steam game window')


def run(tasks, *, park_role=None, live_leader=None, work_round=None, record=False, cycle=False):
    from maa.controller import Win32Controller
    from maa.define import MaaWin32InputMethodEnum as Input, MaaWin32ScreencapMethodEnum as Capture
    from maa.resource import Resource
    from maa.tasker import Tasker
    from maa.toolkit import Toolkit
    from daily.actions import RunDailyTask
    from daily.watchdog_launcher import DesktopWatchdogLauncher

    Toolkit.init_option(str(ROOT / 'userdata/scheduled'))
    resource = Resource()
    if not resource.post_bundle(str(ROOT / 'resource')).wait().succeeded:
        raise RuntimeError('Resource')
    if cycle:
        from daily.cycle import CycleAction
        action = CycleAction(work_round, ROOT / 'userdata')
        tasks = action.tasks()
    else:
        action = RunDailyTask(record=record)
    action.require_home = True
    action.work_round = work_round
    action.park_role = park_role
    action.live_leader = live_leader
    if not resource.register_custom_action('RunDailyTask', action):
        raise RuntimeError('Action')
    hwnd = game_window(Toolkit.find_desktop_windows, os.startfile)
    from daily.window_placement import WindowPlacement, restore_game_window
    from daily.actions import wait_for_game_foreground
    placement = WindowPlacement.load(ROOT)
    wait_for_game_foreground(hwnd, lambda: False)
    if placement is not None:
        restore_game_window(hwnd, placement, lambda: False)
    controller = Win32Controller(hwnd, Capture.Foreground, Input.Seize, Input.Seize)
    tasker = Tasker()
    if not controller.post_connection().wait().succeeded or not tasker.bind(resource, controller):
        raise RuntimeError('Connection')
    launcher = DesktopWatchdogLauncher(ROOT, Path(sys.executable).with_name('python.exe'))
    try:
        os.environ.update(launcher.environment())
        for name, override in tasks:
            print(datetime.now().isoformat(), name, flush=True)
            if not tasker.post_task('Daily_' + name, override).wait().succeeded:
                raise RuntimeError(name)
    finally:
        launcher.close()


def claim_slot(data, target, now):
    if game_day(target.astimezone()) != game_day(now.astimezone()):
        raise ValueError('Expired game day')
    marker = data / 'schedule' / str(int(target.timestamp()))
    marker.parent.mkdir(exist_ok=True)
    marker.touch(exist_ok=False)


def main():
    import msvcrt
    parser = argparse.ArgumentParser()
    parser.add_argument('--at', type=datetime.fromisoformat)
    parser.add_argument('--record', action='store_true', help='Record game video for this run only')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--selected', action='store_true')
    mode.add_argument('--park-role')
    mode.add_argument('--park-catalog', action='store_true')
    mode.add_argument('--check-park-ui')
    mode.add_argument('--live-leader')
    mode.add_argument('--afternoon-work', action='store_true')
    mode.add_argument('--work-round', action='store_true')
    mode.add_argument('--cycle', action='store_true', help='Run a recorded energy cycle at --at')
    mode.add_argument('--check-cycle', action='store_true')
    args = parser.parse_args()
    if (args.work_round or args.cycle) and (not args.at or args.at.tzinfo is None):
        parser.error('--work-round/--cycle requires --at with a time zone')
    os.chdir(ROOT)
    data = ROOT / 'userdata'
    if args.check_cycle:
        import tempfile
        from daily.cycle import CycleAction, check_previous
        check_previous(data)
        with tempfile.TemporaryDirectory() as folder:
            action = CycleAction(datetime.now().astimezone(), folder)
            names = [name for name, _ in action.tasks()]
            nodes = json.loads((ROOT / 'resource/pipeline/tasks.json').read_bytes())
            if not action.record or not all('Daily_' + name in nodes for name in names):
                raise RuntimeError('Invalid cycle')
            print('Cycle ready', names)
        return
    data.mkdir(exist_ok=True)
    with (data / 'scheduled.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        if args.at:
            print('Waiting', args.at.isoformat(), flush=True)
            wait_until(args.at.timestamp())
        print('Starting', datetime.now().isoformat(), flush=True)
        if args.cycle:
            now = datetime.now().astimezone()
            work_round_key(args.at, now)
            from daily.cycle import check_previous
            check_previous(data)
            claim_slot(data, args.at, now)
            return run([], work_round=args.at, record=True, cycle=True)
        tasks = queue(ROOT, args.selected)
        if args.work_round:
            work_round_key(args.at, datetime.now().astimezone())
            tasks.extend([('holowork', {}), ('connect', {})])
            return run(tasks, work_round=args.at, record=args.record)
        if args.afternoon_work:
            if holowork_slot(datetime.now().astimezone()) != 'holowork_afternoon':
                raise ValueError('Afternoon work starts at 16:00 UTC+8')
            tasks.append(('holowork', {}))
        if args.at and args.selected:
            claim_slot(data, args.at, datetime.now())
        run(tasks, park_role=':catalog' if args.park_catalog else (
            ':check:' + args.check_park_ui if args.check_park_ui else args.park_role),
            live_leader=args.live_leader, record=args.record)


if __name__ == '__main__':
    main()

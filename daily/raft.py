"""Raft Chess starts inside the game mode. The pinned pilot owns settlement."""
import json
from pathlib import Path

from .contracts import TaskResult, TaskStatus, ConfigurationError
from .workers import WorkerSupervisor, WorkerError


def run_raft(nav, root, data, config, progress):
    if config.resource_budget is not None:
        raise ConfigurationError('浮台棋未支援指定消耗上限')
    path = root / 'config/modules.json'
    settings = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    python = Path(settings.get('python', root / 'runtime/modules/python.exe'))
    modules = Path(settings.get('module_root', root / 'upstream/holodori/components'))

    def ready(record):
        if record.get('hwnd') != nav.recording.hwnd:
            raise WorkerError('浮台棋與錄影視窗不符')
        return {'hwnd': nav.recording.hwnd}

    def report(record):
        nav.recording.mark('module_status', **record)
        if record.get('state') == 'running':
            progress(TaskResult(TaskStatus.RUNNING, str(record.get('phase')), pending_round=not config.entry_only))

    if not python.is_file() or not (modules / 'puka_puka/pilot.py').is_file():
        raise ConfigurationError('浮台棋模組尚未準備')
    nav.open_raft_portal()
    worker = WorkerSupervisor(root, python, data / 'workers', module_root=modules,
        stopping=lambda: nav.context.tasker.stopping, guard=nav.inputs.check,
        progress=report, emergency_release=lambda: nav.inputs.wait(nav.controller.post_touch_up(0)))
    outcome = worker.run(config, timeout=120 + 900 * config.rounds, on_ready=ready)
    if config.entry_only:
        return TaskResult(TaskStatus.ENTRY_VERIFIED, '浮台棋：' + outcome.evidence['summary'])
    if outcome.completed != config.rounds:
        raise WorkerError('浮台棋結算局數不符')
    return TaskResult(TaskStatus.COMPLETE, '浮台棋已完成結算', outcome.completed)

"""Raft Chess starts inside the game mode. The pinned pilot owns settlement."""
import json
import re
from dataclasses import replace
from pathlib import Path

from .capture import worker_capture
from .contracts import TaskResult, TaskStatus, ConfigurationError
from .resources import ResourceUnavailable
from .workers import WorkerSupervisor, WorkerError


def read_cost(nav, scene):
    areas = {'hub': (1091, 588, 70, 32), 'challenge_continue': (481, 207, 58, 33)}
    if scene not in areas:
        raise ResourceUnavailable('此畫面無法確認浮台棋消耗，未授權開局')
    values = []
    for _ in range(2):
        frame = nav.capture_frame()
        hits = nav.text(frame, '.+', areas[scene], only_rec=True)
        text = hits[0].text.strip() if len(hits) == 1 else ''
        match = re.fullmatch(r'[×xX✕]\s*([1-9][0-9]{0,2})', text)
        if not match:
            raise ResourceUnavailable('無法確認浮台棋能量消耗，未授權開局')
        values.append(int(match[1]))
    if values[0] != values[1]:
        raise ResourceUnavailable('浮台棋能量消耗變動，未授權開局')
    return values[0]


def run_raft(nav, root, data, config, progress):
    completed = spent = 0
    path = root / 'config/modules.json'
    settings = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    python = Path(settings.get('python', root / 'runtime/modules/python.exe'))
    modules = Path(settings.get('module_root', root / 'upstream/holodori/components'))

    def ready(record):
        nonlocal spent
        if record.get('hwnd') != nav.recording.hwnd:
            raise WorkerError('浮台棋與錄影視窗不符')
        if not config.entry_only and record['phase'] == 'challenge_low_energy':
            raise ResourceUnavailable('浮台棋續關能量不足，未開局或補充能量')
        if not config.entry_only and config.resource_budget is not None:
            cost = read_cost(nav, record['phase'])
            if spent + cost > config.resource_budget:
                raise ResourceUnavailable(f'浮台棋本局需要 {cost} 能量，剩餘預算 {config.resource_budget-spent}')
            nav.recording.mark('raft_budget', cost=cost, previous=spent, limit=config.resource_budget)
            spent += cost
        return {'hwnd': nav.recording.hwnd}

    def report(record):
        nav.recording.mark('module_status', **record)
        if record.get('state') == 'running':
            progress(TaskResult(TaskStatus.RUNNING, str(record.get('phase')), completed, pending_round=not config.entry_only))

    if not python.is_file() or not (modules / 'puka_puka/pilot.py').is_file():
        raise ConfigurationError('浮台棋模組尚未準備')
    nav.open_raft_portal()
    worker = WorkerSupervisor(root, python, data / 'workers', module_root=modules,
        stopping=lambda: nav.context.tasker.stopping, guard=nav.inputs.check,
        progress=report, emergency_release=lambda: nav.inputs.wait(nav.controller.post_touch_up(0)))
    bounded = config.resource_budget is not None and not config.entry_only
    request = replace(config, rounds=1) if bounded else config
    while completed < config.rounds:
        try:
            with worker_capture(nav):
                outcome = worker.run(request, timeout=120 + 900 * request.rounds, on_ready=ready)
        except ResourceUnavailable as error:
            return TaskResult(TaskStatus.SKIPPED, str(error), completed)
        if config.entry_only:
            return TaskResult(TaskStatus.ENTRY_VERIFIED, '浮台棋：' + outcome.evidence['summary'])
        if outcome.completed != request.rounds:
            raise WorkerError('浮台棋結算局數不符')
        completed += outcome.completed
        progress(TaskResult(TaskStatus.RUNNING, '浮台棋已完成結算', completed))
    return TaskResult(TaskStatus.COMPLETE, '浮台棋已完成結算', completed)

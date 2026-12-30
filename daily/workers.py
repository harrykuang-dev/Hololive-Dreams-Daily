"""Bounded, isolated upstream execution with an explicit completion handshake."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import time
import uuid

from .contracts import TaskConfig
from .inputs import Cancelled
from .navigation import FrameUnconfirmed
from .worker_start import authorize_start


class WorkerError(RuntimeError):
    pass


@dataclass(frozen=True)
class WorkerOutcome:
    completed: int
    evidence: dict


class WorkerSupervisor:
    def __init__(self, root: Path, python: Path, sessions: Path, *,
                 stopping=lambda: False, emergency_release=lambda: None,
                 command_factory=None, guard=lambda: None, progress=lambda record: None,
                 module_root=None):
        self.root, self.python, self.sessions = root, python, sessions
        self.stopping = stopping
        self.emergency_release = emergency_release
        self.command_factory = command_factory
        self.guard, self.progress = guard, progress
        self.module_root = module_root or root / 'upstream/holodori/components'
        self.process = None

    @staticmethod
    def read_status(path, job_id):
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            return record if record.get('job_id') == job_id else None
        except (OSError, ValueError, AttributeError):
            return None

    def run(self, config: TaskConfig, *, timeout: float = 900,
            stop_grace: float = 10, on_ready=None) -> WorkerOutcome:
        if self.process is not None:
            raise WorkerError('Another module still owns the game')
        if config.task not in ('fishing', 'jump_rope', 'cooking', 'high_low', 'puka_puka'):
            raise WorkerError('Live cannot be delegated to a minigame worker')
        if self.stopping(): raise Cancelled('已停止')
        self.guard()
        job_id = uuid.uuid4().hex
        directory = self.sessions / job_id
        directory.mkdir(parents=True, exist_ok=False)
        config_path, status_path, stop_path = (directory / name for name in
                                             ('config.json', 'status.json', 'stop'))
        config_path.write_text(json.dumps(config.to_dict()), encoding='utf-8')
        command = ([str(self.python), '-I', '-B', '-u', '-X', 'utf8', str(self.root / 'agent/module_worker.py'),
                    '--config', str(config_path), '--status', str(status_path),
                    '--stop', str(stop_path), '--job-id', job_id,
                    '--parent-pid', str(os.getpid()), '--module-root', str(self.module_root)]
                   if self.command_factory is None else
                   self.command_factory(config_path, status_path, stop_path, job_id))
        timed_out = cancelled = False
        forced = False
        guard_error = last_status = None
        authorized = waiting_for_frame = False
        high_low_credit = 0
        started = time.monotonic()
        job = None
        try:
            with (directory / 'worker.log').open('w', encoding='utf-8') as log:
                self.process = subprocess.Popen(command, cwd=self.root, stdout=log, stderr=log,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                    env={**os.environ, 'PYTHONUTF8': '1'})
                if os.name == 'nt' and self.command_factory is None and (self.module_root.parent / 'holodori').is_dir():
                    import win32job
                    job = win32job.CreateJobObject(None, '')
                    kind = win32job.JobObjectExtendedLimitInformation
                    info = win32job.QueryInformationJobObject(job, kind)
                    info['BasicLimitInformation']['LimitFlags'] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                    win32job.SetInformationJobObject(job, kind, info)
                    win32job.AssignProcessToJobObject(job, int(self.process._handle))
                stopping_at = None
                pending = directory / 'focus_pending'
                resume_at = None
                while self.process.poll() is None:
                    if guard_error is None:
                        try:
                            self.guard()
                            if config.task == 'jump_rope' and pending.exists():
                                if resume_at is None:
                                    resume_at = time.monotonic() + .45
                                elif time.monotonic() >= resume_at:
                                    pending.unlink(missing_ok=True)
                                    resume_at = None
                        except Exception as error:
                            guard_error = error
                    status = self.read_status(status_path, job_id)
                    if status is not None and status != last_status:
                        if (authorized and config.task == 'high_low' and status.get('state') == 'running'
                                and status.get('phase') == 'settled'):
                            credit = status.get('credited')
                            if type(credit) is int and credit > high_low_credit:
                                high_low_credit = credit
                                started = time.monotonic()
                        self.progress(status)
                        last_status = status
                    if (status is not None and status.get('state') == 'ready' and not authorized
                            and guard_error is None and not self.stopping()
                            and (waiting_for_frame or time.monotonic()-started < timeout)):
                        if on_ready is None:
                            raise WorkerError('Worker readiness has no start preflight')
                        self.guard()
                        try:
                            metadata = on_ready(status)
                        except FrameUnconfirmed:
                            waiting_for_frame = True
                            time.sleep(.2)
                            continue
                        self.guard()
                        if self.process.poll() is not None:
                            raise WorkerError('小遊戲模組在資源確認期間已結束')
                        if self.stopping():
                            raise Cancelled('已停止，未授權小遊戲輸入')
                        authorize_start(directory / 'start.json', job_id, metadata)
                        authorized = True
                        if waiting_for_frame or config.task == 'high_low':
                            started = time.monotonic()
                            waiting_for_frame = False
                    if self.stopping(): cancelled = True
                    if not waiting_for_frame and time.monotonic() - started >= timeout: timed_out = True
                    if cancelled or timed_out or guard_error is not None:
                        stop_path.touch(exist_ok=True)
                        if stopping_at is None: stopping_at = time.monotonic()
                        if time.monotonic() - stopping_at >= stop_grace:
                            self.process.terminate()
                            self.process.wait(timeout=5)
                            forced = True
                            break
                    time.sleep(.05)
                exit_code = self.process.returncode
            if cancelled: raise Cancelled('已停止小遊戲')
            if guard_error is not None: raise guard_error
            if timed_out and authorized and config.task == 'high_low':
                raise WorkerError(f'比大小連續 {timeout:g} 秒未確認新入帳，已保存診斷')
            if timed_out: raise WorkerError('小遊戲執行逾時，已保存診斷')
            record = self.read_status(status_path, job_id)
            if exit_code == 2 and record and record.get('state') == 'cancelled':
                raise Cancelled('已停止小遊戲')
            if exit_code != 0 or not record or record.get('state') != 'complete':
                raise WorkerError((record or {}).get('error', '小遊戲未回報完成證據'))
            completed = record.get('completed')
            minimum = 0 if config.task == 'puka_puka' and config.entry_only else 1
            if type(completed) is not int or completed < minimum:
                raise WorkerError('小遊戲完成數量無效')
            self.guard()
            self.progress(record)
            return WorkerOutcome(completed, record)
        finally:
            # Unexpected errors must not leave an upstream process running.
            if self.process is not None and self.process.poll() is None:
                stop_path.touch(exist_ok=True)
                try:
                    self.process.wait(timeout=stop_grace)
                except subprocess.TimeoutExpired:
                    self.process.terminate()
                    self.process.wait(timeout=5)
                    forced = True
            # The caller releases the known module input domain after a forced
            # termination, before any other executor may obtain ownership.
            try:
                if forced:
                    self.emergency_release()
            finally:
                self.process = None
                if job is not None:
                    job.Close()

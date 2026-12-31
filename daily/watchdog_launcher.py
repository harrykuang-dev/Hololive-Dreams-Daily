"""Start the fixed watchdog under the desktop launcher, outside the GUI's agent job."""
import ctypes
from ctypes import wintypes
import json
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading

from .game_process import ParentProcess, WindowsProcessBackend, process_creation_time


PIPE_ENV = 'HOLODORI_WATCHDOG_PIPE'
TOKEN_ENV = 'HOLODORI_WATCHDOG_TOKEN'
CREATE_FLAGS = (getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                | getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0)
                | getattr(subprocess, 'ABOVE_NORMAL_PRIORITY_CLASS', 0))


def watchdog_flags(parent_pid):
    if parent_pid == os.getpid():
        return CREATE_FLAGS & ~getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0)
    return CREATE_FLAGS


def session_directory(root):
    return root / 'userdata/daily/auto-watch'


class WatchdogProcess:
    """Observe the launcher's child through a retained Windows process handle."""
    def __init__(self, pid, creation, python):
        self.pid = pid
        self.backend = WindowsProcessBackend()
        self.handle = self.backend.open_signal_process(pid)
        try:
            if (self.backend.creation_time(self.handle) != creation
                    or Path(self.backend.image_path(self.handle)).resolve() != Path(python).resolve()):
                raise RuntimeError('獨立監督程序身分不符')
            self.get_exit = self.backend.kernel.GetExitCodeProcess
            self.get_exit.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            self.get_exit.restype = wintypes.BOOL
        except BaseException:
            self.close()
            raise

    def poll(self):
        if self.backend.is_running(self.handle):
            return None
        code = wintypes.DWORD()
        if not self.get_exit(self.handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return code.value

    def wait(self, timeout=None):
        milliseconds = 0xFFFFFFFF if timeout is None else max(0, round(timeout * 1000))
        result = self.backend.kernel.WaitForSingleObject(self.handle, milliseconds)
        if result == 0x102:
            raise subprocess.TimeoutExpired('auto_watch_worker', timeout)
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        return self.poll()

    def close(self):
        if self.handle is not None:
            self.backend.close_handle(self.handle)
            self.handle = None


def start_from_desktop(root, python, config_path):
    pipe, token = os.environ.get(PIPE_ENV), os.environ.get(TOKEN_ENV)
    if not pipe or not token:
        return None
    if config_path != session_directory(root) / config_path.parent.name / 'config.json':
        raise RuntimeError('多人倒數監督設定不在桌面程式的工作目錄')
    with Client(pipe, family='AF_PIPE', authkey=bytes.fromhex(token)) as link:
        link.send_bytes(config_path.parent.name.encode('ascii'))
        if not link.poll(5):
            raise RuntimeError('桌面啟動器未回應多人倒數監督請求')
        response = json.loads(link.recv_bytes(4096))
    if response.get('error'):
        raise RuntimeError(response['error'])
    return WatchdogProcess(response['pid'], response['creation'], python)


class DesktopWatchdogLauncher:
    def __init__(self, root, python):
        self.root, self.python = root.resolve(), python.resolve()
        self.pipe = r'\\.\pipe\HololiveDreamsDaily-' + secrets.token_hex(16)
        self.key = secrets.token_bytes(32)
        self.listener = Listener(self.pipe, family='AF_PIPE', authkey=self.key)
        self.children = {}
        self.worker = threading.Thread(target=self.serve, daemon=True)
        self.worker.start()

    def environment(self):
        return {**os.environ, PIPE_ENV: self.pipe, TOKEN_ENV: self.key.hex()}

    def serve(self):
        while True:
            try:
                link = self.listener.accept()
            except (EOFError, OSError):
                return
            except AuthenticationError:
                continue
            with link:
                try:
                    if not link.poll(2):
                        continue
                    response = self.start_worker(link.recv_bytes(64).decode('ascii'))
                except Exception as error:
                    response = {'error': f'桌面啟動器無法啟動多人倒數監督：{error}'}
                try:
                    link.send_bytes(json.dumps(response).encode('utf-8'))
                except (EOFError, OSError):
                    pass

    def start_worker(self, job_id):
        if not re.fullmatch(r'[0-9a-f]{32}', job_id):
            raise ValueError('Invalid watchdog job id')
        self.children = {job: child for job, child in self.children.items() if child.poll() is None}
        if self.children:
            raise RuntimeError('仍有倒數監督程序執行中')
        directory = session_directory(self.root) / job_id
        config_path = directory / 'config.json'
        if directory.resolve() != directory or config_path.resolve() != config_path:
            raise ValueError('Unexpected watchdog configuration location')
        config = json.loads(config_path.read_text(encoding='utf-8'))
        if config.get('job_id') != job_id or config.get('input_protocol') != 1:
            raise ValueError('Unexpected watchdog configuration')
        parent = ParentProcess(config['parent_pid'], expected_creation=config['parent_creation'])
        try:
            if Path(parent.backend.image_path(parent.handle)).resolve() != Path(self.python).resolve():
                raise ValueError('Unexpected watchdog request owner')
            # The broker only starts this known script, never a caller-supplied command.
            with (directory / 'watchdog.log').open('a', encoding='utf-8') as log:
                child = subprocess.Popen([str(self.python), '-I', '-B', '-X', 'utf8',
                                          str(self.root / 'agent/auto_watch_worker.py'), '--config', str(config_path)],
                                         cwd=self.root, stdout=log, stderr=log,
                                         creationflags=watchdog_flags(config['parent_pid']))
            self.children[job_id] = child
            return {'pid': child.pid, 'creation': process_creation_time(child.pid)}
        finally:
            parent.close()

    def close(self):
        self.listener.close()

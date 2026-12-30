"""Maa controller input ownership and guaranteed key release."""
from __future__ import annotations

from contextlib import contextmanager
import threading
import time


class Cancelled(RuntimeError):
    pass


class InputFailure(RuntimeError):
    pass


class CursorInterrupted(InputFailure):
    pass


class Inputs:
    RIGHT_ALT = 0xA5

    def __init__(self, controller, *, stopping=lambda: False, guard=lambda: None,
                 trace=lambda *args, **kwargs: None):
        self.controller = controller
        self.stopping = stopping
        self.guard, self.trace = guard, trace
        self.held: set[int] = set()
        self._owner = threading.get_ident()
        self.validate = lambda *args: None

    def check(self):
        if threading.get_ident() != self._owner:
            raise InputFailure('Input ownership changed')
        if self.stopping():
            raise Cancelled('已停止')
        self.guard()

    @staticmethod
    def wait(job):
        result = job.wait()
        if hasattr(result, 'succeeded') and not result.succeeded:
            raise InputFailure('Game input failed')

    def down(self, key: int, *, before_post=None):
        self.check()
        if key != self.RIGHT_ALT:
            self.validate()
        self.trace('key_down', key=key)
        # Audit hooks can block while recording, cancellation or supervision
        # changes. Recheck before posting any new system input.
        self.check()
        if before_post is not None:
            before_post()
        if key != self.RIGHT_ALT:
            self.validate()
        # Remember it before posting: a failed acknowledgement can still mean key-down happened.
        self.held.add(key)
        self.wait(self.controller.post_key_down(key))

    def up(self, key: int):
        self.wait(self.controller.post_key_up(key))
        self.held.discard(key)
        self.trace('key_up', key=key)

    @contextmanager
    def cursor(self):
        try:
            self.down(self.RIGHT_ALT)
            self.pause(.08)
            self.check()
            self.wait(self.controller.post_relative_move(1, 0))
            self.trace('mouse_move', dx=1, dy=0)
            self.pause(.08)
            yield
            self.pause(.05)
        finally:
            self.release_all()

    def click(self, x: int, y: int, *, before_post=None):
        for attempt in range(2):
            self.check()
            committing = acknowledged = False
            try:
                with self.cursor():
                    self.check()
                    self.validate(x, y)
                    self.trace('click', x=x, y=y)
                    self.check()
                    committing = True
                    if before_post is not None:
                        before_post()
                    self.check()
                    self.wait(self.controller.post_click(x, y))
                    acknowledged = True
                return
            except CursorInterrupted:
                if acknowledged:
                    self.trace('focus_restored_after_click', x=x, y=y)
                    return
                if committing or attempt:
                    raise
                self.trace('cursor_interrupted_before_click', x=x, y=y)
                self.validate(x, y)

    def swipe(self, x, start, end, duration=650):
        with self.cursor():
            self.validate()
            self.trace('swipe', x=x, start=start, end=end, duration=duration)
            self.check()
            self.wait(self.controller.post_swipe(x, start, x, end, duration))

    def clear_footer(self):
        with self.cursor():
            self.check()
            self.trace('mouse_move', dx=0, dy=-100)
            self.wait(self.controller.post_relative_move(0, -100))

    def key(self, key: int, duration: float = 0.05, *, before_post=None):
        if not 0 < duration <= 0.75:
            raise ValueError('Movement segments must be bounded to 750 ms')
        try:
            self.down(key, before_post=before_post)
            self.pause(duration)
        finally:
            self.release_all()

    def look(self, dx: int, dy: int = 0):
        self.check()
        self.validate()
        if self.held:
            raise InputFailure('Camera movement requires released keys')
        if any(type(value) is not int or abs(value) > 120 for value in (dx, dy)):
            raise ValueError('Camera segments must be integers within120pixels')
        self.trace('mouse_move', dx=dx, dy=dy, mode='camera')
        self.check()
        self.validate()
        self.wait(self.controller.post_relative_move(dx, dy))

    def pause(self, duration: float):
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            self.check()
            time.sleep(min(.02, max(0, deadline - time.monotonic())))

    def release_all(self):
        failures = []
        for key in tuple(self.held):
            try:
                self.up(key)
            except Exception as error:
                failures.append(error)
        if failures:
            raise InputFailure('Failed to release all held keys') from failures[0]


# -*- coding: utf-8 -*-
"""翻译任务管理器：每项目同时最多一个任务；注册/取消/查询。"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import os
import threading
import time
from dataclasses import dataclass, field


@dataclass
class TaskInfo:
    task: asyncio.Task
    cancel_event: asyncio.Event
    kind: str = "translate"          # translate | ocr
    started_at: float = field(default_factory=time.time)
    last_result: dict = field(default_factory=dict)


class TaskManager:
    def __init__(self):
        self._tasks: dict[str, TaskInfo] = {}
        self._gate = threading.Lock()
        self._recovering: set[str] = set()

    @contextmanager
    def recovery_slot(self, pid: str):
        """只把登记动作串行化，不能持锁查询或迁移 SQLite。"""
        pid = os.path.normcase(pid)
        with self._gate:
            acquired = pid not in self._recovering and not self.is_running(pid)
            if acquired:
                self._recovering.add(pid)
        try:
            yield acquired
        finally:
            if acquired:
                with self._gate:
                    self._recovering.discard(pid)

    def is_running(self, pid: str) -> bool:
        info = self._tasks.get(os.path.normcase(pid))
        return bool(info and not info.task.done())

    def running_kind(self, pid: str) -> str | None:
        info = self._tasks.get(os.path.normcase(pid))
        if info and not info.task.done():
            return info.kind
        return None

    def start(self, pid: str, kind: str = "translate", concurrency: int = 0,
              batch_size: int = 0) -> tuple[bool, str]:
        """启动任务（translate/ocr/nav）。每项目同时最多一个任务。"""
        with self._gate:
            if os.path.normcase(pid) in self._recovering:
                return False, "本书正在恢复中，请稍后重试"
            return self._start_locked(pid, kind, concurrency, batch_size)

    def _start_locked(self, pid: str, kind: str, concurrency: int,
                      batch_size: int) -> tuple[bool, str]:
        cur = self.running_kind(pid)
        if cur:
            label = {"ocr": "识别", "nav": "目录生成"}.get(cur, "翻译")
            return False, f"{label}任务已在运行"
        cancel_event = asyncio.Event()
        if kind == "ocr":
            from .vision.runner import ocr_project
            task = asyncio.create_task(ocr_project(pid, cancel_event))
        elif kind == "nav":
            from .navgen import generate_nav
            task = asyncio.create_task(generate_nav(pid, cancel_event))
        else:
            from .translate.runner import translate_project
            task = asyncio.create_task(translate_project(pid, cancel_event, concurrency, batch_size))
        self._tasks[os.path.normcase(pid)] = TaskInfo(task=task, cancel_event=cancel_event, kind=kind)
        task.add_done_callback(lambda _t: self._cleanup(pid, task))
        return True, ""

    def _cleanup(self, pid: str, task: asyncio.Task):
        info = self._tasks.get(os.path.normcase(pid))
        if info and info.task is task and task.done():
            if not task.cancelled():
                try:
                    info.last_result = task.result()
                except Exception:
                    pass
            self._tasks.pop(os.path.normcase(pid), None)

    def cancel(self, pid: str) -> bool:
        """优雅暂停：置位取消事件（worker 在检查点退出），不硬杀。"""
        info = self._tasks.get(os.path.normcase(pid))
        if not info or info.task.done():
            return False
        info.cancel_event.set()
        return True

    def stop_hard(self, pid: str) -> bool:
        """强制取消（仅用于进程退出等场景）。"""
        info = self._tasks.get(os.path.normcase(pid))
        if not info or info.task.done():
            return False
        info.task.cancel()
        return True

    def get(self, pid: str) -> TaskInfo | None:
        return self._tasks.get(os.path.normcase(pid))

    def all_running(self) -> list[str]:
        return [pid for pid, i in self._tasks.items() if not i.task.done()]


manager = TaskManager()

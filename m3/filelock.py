"""跨进程文件锁（只用标准库；POSIX 用 fcntl，Windows 用 msvcrt）。

用于两个 M3 服务实例共用同一数据目录时串行化写操作（收藏、反馈、归档/恢复/删除、
审计日志）以及标记“某会话正在分析中”。Python 3.8+ 可用，不引入第三方依赖。

约定：锁文件本身不存业务数据，只用于加锁；POSIX 用 flock（非阻塞轮询 + 超时），
Windows 用 msvcrt.locking 锁文件第 0 字节（非阻塞轮询 + 超时）。锁在进程退出或文件
句柄关闭时由操作系统自动释放，不会因崩溃遗留死锁。
"""
from __future__ import annotations

import errno
import os
import time
from pathlib import Path

if os.name == "nt":  # pragma: no cover - Windows 分支在 Linux 沙箱不执行
    import msvcrt
else:
    import fcntl

_BUSY_ERRNOS = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}


class LockBusy(TimeoutError):
    """在超时时间内未拿到文件锁。"""


class FileLock:
    """非重入的跨进程排他文件锁。

    用法：
        with FileLock(path, timeout=5):
            ...
    或在需要区分超时的场景手动 acquire()/release()。
    """

    def __init__(self, path, timeout: float = 30.0, poll: float = 0.02):
        self.path = Path(path)
        self.timeout = float(timeout)
        self.poll = max(0.005, float(poll))
        self._handle = None

    def _try_lock(self, handle) -> None:
        if os.name == "nt":  # pragma: no cover - 由 Windows 实机验证
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(self, handle) -> None:
        if os.name == "nt":  # pragma: no cover - 由 Windows 实机验证
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def acquire(self, timeout: float | None = None) -> "FileLock":
        if self._handle is not None:
            return self
        wait = self.timeout if timeout is None else float(timeout)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        deadline = time.monotonic() + max(0.0, wait)
        while True:
            try:
                self._try_lock(handle)
                self._handle = handle
                return self
            except OSError as exc:
                busy = isinstance(exc, BlockingIOError) or getattr(exc, "errno", None) in _BUSY_ERRNOS
                if not busy or time.monotonic() >= deadline:
                    handle.close()
                    if busy:
                        raise LockBusy("等待文件锁超时：%s" % self.path.name)
                    raise
                time.sleep(self.poll)

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            self._unlock(handle)
        except OSError:
            pass
        finally:
            try:
                handle.close()
            except OSError:
                pass

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

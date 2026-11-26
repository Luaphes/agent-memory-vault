"""共享文件写入：多个 agent 可能同时追加同一个 JSONL，统一走这里加锁。"""
import fcntl
import json
import os
import tempfile
from contextlib import contextmanager


@contextmanager
def dir_lock(directory):
    """目录级排他锁（<dir>/.append.lock）。追加和改写同目录下的共享文件都要持有它。"""
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory / ".append.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def dump(record):
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def append_jsonl(path, records, locked=False):
    """追加若干行并 fsync。locked=True 表示调用方已持有 dir_lock。"""
    def _write():
        with open(path, "a") as f:
            for r in records:
                f.write(dump(r) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(path, 0o600)
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if locked:
        _write()
    else:
        with dir_lock(path.parent):
            _write()


def rewrite_jsonl(path, records):
    """原子改写（调用方必须已持有 dir_lock）：临时文件 + fsync + replace。"""
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            for r in records:
                f.write(dump(r) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

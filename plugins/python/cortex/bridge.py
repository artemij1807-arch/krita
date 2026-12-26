# SPDX-License-Identifier: GPL-3.0-or-later
"""Private per-user file queue. No network listener, code execution or agent paths."""
import json
import os
from pathlib import Path
import re
import secrets
import time

HOME = Path.home()/".krita-cortex"
MAX = 1024*1024
ID = re.compile(r"[a-f0-9]{32}")


def atomic(path, obj):
    tmp = path.with_suffix("."+secrets.token_hex(8)+".tmp")
    with tmp.open("x", encoding="utf-8") as file:
        json.dump(obj, file, ensure_ascii=False, allow_nan=False)
    tmp.replace(path)


def read(path, limit=MAX):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Invalid queue entry")
    with path.open("rb") as file:
        data = file.read(limit+1)
    if len(data) > limit:
        raise ValueError("Queue entry too large")
    return json.loads(data)


def session():
    try:
        key = read(HOME/"active.json")["key"]
        if not ID.fullmatch(key):
            raise ValueError()
        return HOME/key
    except (OSError, KeyError, ValueError, TypeError):
        raise RuntimeError("Start Cortex in Krita under Tools > Scripts on this machine") from None


def request(command, timeout=180):
    box = session()
    key = secrets.token_hex(16)
    payload = dict(command=command, deadline=time.time()+timeout)
    if len(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()) > MAX:
        raise ValueError("Split request: maximum 1 MiB")
    atomic(box/(key+".ask"), payload)
    reply = box/(key+".reply")
    stop = time.monotonic()+timeout
    while not reply.exists():
        if time.monotonic() > stop:
            (box/(key+".cancel")).touch()
            raise TimeoutError(f"{key}: status uncertain; inspect state before retrying")
        time.sleep(0.06)
    result = read(reply, 32*MAX)
    reply.unlink()
    if "error" in result:
        raise RuntimeError(result["error"])
    return result


class Queue:
    def __init__(self):
        HOME.mkdir(mode=0o700, exist_ok=True)
        if HOME.is_symlink() or (os.name == "posix" and
                (HOME.stat().st_uid != os.getuid() or HOME.stat().st_mode & 0o077)):
            raise RuntimeError("Expected private ~/.krita-cortex (mode 0700)")
        self.box = HOME/secrets.token_hex(16)
        self.box.mkdir(mode=0o700)
        atomic(HOME/"active.json", {"key": self.box.name})
        self.key = self.job = None
        self.busy = False
        self.closing = False

    def close(self):
        self.closing = True
        try:
            if session() == self.box:
                (HOME/"active.json").unlink()
        except (RuntimeError, FileNotFoundError):
            pass
        if not self.busy:
            self.tick(None)

    def finish(self, result):
        key, self.key, self.job = self.key, None, None
        atomic(self.box/(key+".reply"), result)

    def tick(self, dispatch):
        if self.busy:
            return
        self.busy = True
        try:
            if not self.key:
                tasks = sorted(p for p in self.box.glob("*.ask") if ID.fullmatch(p.stem))
                if not tasks:
                    return
                path = tasks[0]
                self.key = path.stem
                try:
                    data = read(path)
                finally:
                    path.unlink(missing_ok=True)
                self.deadline = float(data["deadline"])
                if not self.closing:
                    self.job = dispatch(data["command"])
            if self.closing or time.time() > self.deadline or (self.box/(self.key+".cancel")).exists():
                if self.job is not None:
                    self.job.close()
                raise RuntimeError("Cancelled; inspect state for partial changes")
            try:
                next(self.job)
            except StopIteration as done:
                self.finish(done.value)
        except Exception as exc:
            if not self.key:
                raise
            self.finish({"error": f"{type(exc).__name__}: {exc}. Inspect state before retrying"})
        finally:
            self.busy = False
        if self.closing:
            for path in self.box.glob("*.ask"):
                if ID.fullmatch(path.stem):
                    path.unlink(missing_ok=True)
                    atomic(path.with_suffix(".reply"), {"error": "Session stopped"})

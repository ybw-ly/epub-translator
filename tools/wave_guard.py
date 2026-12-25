"""Shared guards for the manually invoked translator load tools."""
import contextlib
import os
import msvcrt
from pathlib import Path

HERE = Path(__file__).resolve().parent


def stopped():
    flags = ("STOP", "PAUSED", "burn.stop", "burn.disabled", "burn_STOP")
    return (os.getenv("BURN_DISABLED", "").lower() in ("1", "yes", "true")
            or any((d / name).exists() for d in {HERE, HERE.parent, Path.cwd()} for name in flags))


def valid_pid(pid):
    return isinstance(pid, str) and len(pid) == 8 and pid.isascii() and pid.isalnum()


def status(data):
    if type(data.get("running")) is not bool or data.get("ok", True) is not True:
        raise ValueError("unknown status")
    task = data.get("task") or {}
    if (task.get("last_result") or {}).get("stopped") == "paused" or data.get("paused"):
        raise ValueError("paused")
    st = data["stats"]
    if (type(st["n_blocks"]) is not int or type(st["n_done"]) is not int
            or not 0 <= st["n_done"] <= st["n_blocks"] or st["n_blocks"] == 0):
        raise ValueError("unknown counts")
    return st, data["running"]


@contextlib.contextmanager
def exclusive(name):
    with (HERE / ("." + name + ".lock")).open("a+b") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        yield

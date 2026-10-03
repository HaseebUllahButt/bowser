"""Human takeover shared by CLI calls and browser daemons, without a daemon queue."""

import fcntl
import json
import os
import time

RUNTIME = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "bowser-computer")


class ControlError(Exception):
    pass


def read():
    try:
        with open(os.path.join(RUNTIME, "control.json"), encoding="utf-8") as file:
            state = json.load(file)
        if type(state.get("paused")) is not bool or type(state.get("generation")) is not int:
            raise ValueError("invalid control state")
        return state
    except FileNotFoundError:
        return {"paused": False, "generation": 0}
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise ControlError("Cannot read human-control state; run bowser-computer resume to reset it") from exc


def change(paused=None):
    os.makedirs(RUNTIME, mode=0o700, exist_ok=True)
    with open(os.open(os.path.join(RUNTIME, "control.lock"), os.O_CREAT | os.O_RDWR, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if paused is None:
            paused = not read()["paused"]
        state = {"paused": paused, "generation": time.time_ns()}
        temporary = os.path.join(RUNTIME, f".control-{os.getpid()}")
        try:
            with open(os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "w") as file:
                json.dump(state, file)
            os.replace(temporary, os.path.join(RUNTIME, "control.json"))
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    return {"ok": True, **state, "note": "Human control: automation paused" if paused else "Automation enabled"}


def check(generation=None):
    state = read()
    if state["paused"]:
        raise ControlError("Human control: automation paused. Press F9 in the viewer or run bowser-computer resume.")
    if generation is not None and generation != state["generation"]:
        raise ControlError("Control changed during this request; the remaining actions were cancelled. Submit a new plan.")
    return state["generation"]

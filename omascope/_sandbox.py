"""Time-bound supervision of each disposable broker/QuickJS process group."""

import os
import signal
import subprocess
import sys

from ._wire import CODE_BYTES, FRAME_BYTES, frame, loads

WALL_SECONDS = 12


class ExecutionError(Exception):
    """A safely reportable execution failure."""


def _stop(broker):
    try:
        os.killpg(broker.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        broker.wait(timeout=0.25)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(broker.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        broker.wait()


def execute(code):
    try:
        size = len(code.encode("utf-8")) if isinstance(code, str) else 0
    except UnicodeError:
        size = 0
    if not 0 < size <= CODE_BYTES or "\0" in code:
        raise ExecutionError("code must be a nonempty UTF-8 string of at most 16 KiB, without NUL")
    if sys.platform != "linux":
        raise ExecutionError("JavaScript isolation requires Linux seccomp")
    try:
        with subprocess.Popen(
            [sys.executable, "-B", "-m", "omascope._broker"], start_new_session=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as broker:
            try:
                out, _ = broker.communicate(frame({"code": code}), timeout=WALL_SECONDS)
            except subprocess.TimeoutExpired as exc:
                raise ExecutionError("JavaScript execution timed out (wall limit)") from exc
            finally:
                if broker.returncode is None:
                    _stop(broker)
            # The trusted broker emits at most one bounded frame.
            if broker.returncode != 0 or len(out) > FRAME_BYTES:
                raise ValueError("invalid broker status")
        message = loads(out)
        if message.get("ok") is True:
            return {"result": message["value"]}
        if message.get("ok") is False and isinstance(message.get("error"), str):
            raise ExecutionError(message["error"])
    except (OSError, ValueError, KeyError, AttributeError, RecursionError) as exc:
        raise ExecutionError("Isolated JavaScript execution unavailable") from exc
    raise ExecutionError("Invalid response from isolated JavaScript execution")

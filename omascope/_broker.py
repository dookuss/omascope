"""Trusted broker; the worker never imports the file backend."""

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from ._api import valid_args
from ._wire import ARGS_BYTES, MAX_CALLS, frame, read_frame

_WORKER = Path(__file__).with_name("_worker.py").resolve()
# -I ignores PYTHONPATH/user site. Add only the trusted directory for _wire.
_START_WORKER = (
    "import sys; sys.path.append(sys.argv[1]); "
    "from _worker import main; main()"
)


def _error(message):
    return {"ok": False, "error": message}


def _call_backend(name, args):
    if not valid_args(name, args):
        return frame(_error("Invalid arguments for local file API"))
    try:
        frame(args, ARGS_BYTES)
    except ValueError:
        return frame(_error("API arguments exceed the byte limit"))
    try:
        from .backend import call

        result = call(name, args)
        if not isinstance(result, dict):
            raise TypeError("invalid backend response")
        return frame({"ok": True, "value": result})
    except Exception:
        return frame(_error("Local file API failed or exceeded its response limit"))


def _serve_worker(request):
    worker = subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", _START_WORKER, str(_WORKER.parent)],
        cwd="/", env={}, close_fds=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert worker.stdin is not None and worker.stdout is not None
    started = time.monotonic()
    called_tools = []
    outcome = None
    try:
        worker.stdin.write(frame(request))
        worker.stdin.flush()
        calls = 0
        while True:
            try:
                message = read_frame(worker.stdout)
            except EOFError:
                if worker.wait() == -signal.SIGXCPU:
                    outcome = _error("JavaScript execution timed out (CPU limit)")
                    return outcome
                outcome = _error("JavaScript worker stopped without a result")
                return outcome
            if not isinstance(message, dict):
                break
            if message.keys() == {"ok", "value"} and message["ok"] is True:
                outcome = message
                return outcome
            if (message.keys() == {"ok", "error"} and message["ok"] is False
                    and isinstance(message["error"], str)):
                outcome = message
                return outcome
            if message.keys() != {"call", "args"}:
                break
            calls += 1
            if calls > MAX_CALLS:
                outcome = _error("JavaScript exceeded the API call limit")
                return outcome
            if isinstance(message["call"], str):
                called_tools.append(message["call"])
            worker.stdin.write(_call_backend(message["call"], message["args"]))
            worker.stdin.flush()
        outcome = _error("Invalid response from JavaScript worker")
        return outcome
    finally:
        worker.kill()
        worker.stdin.close()
        worker.stdout.close()
        worker.wait()
        try:
            from ._audit import record
            ok_flag = isinstance(outcome, dict) and outcome.get("ok") is True
            err_msg = "" if ok_flag else (outcome.get("error", "") if isinstance(outcome, dict) else "aborted")
            record(called_tools, (time.monotonic() - started) * 1000.0, ok_flag, err_msg)
        except Exception:
            pass


def _terminate(_signal, _stack):
    raise SystemExit(1)  # Run worker cleanup when the supervisor hits its wall deadline.


def main():
    signal.signal(signal.SIGTERM, _terminate)
    # Reserve the result pipe; backend logging must never become protocol output.
    with os.fdopen(os.dup(1), "wb") as result:
        os.dup2(2, 1)
        try:
            response = _serve_worker(read_frame(sys.stdin.buffer))
        except (OSError, EOFError, ValueError, RecursionError):
            response = _error("Isolated JavaScript worker unavailable or invalid response")
        result.write(frame(response))


if __name__ == "__main__":
    main()

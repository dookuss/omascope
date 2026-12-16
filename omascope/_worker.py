"""Standalone QuickJS process: no backend, no environment, no ambient I/O."""

import ctypes
import errno
import resource
import sys

# The isolated launcher admits only the installed runtime and this trusted package dir.
from _wire import ARGS_BYTES, FRAME_BYTES, dumps, frame, loads, read_frame


def restrict_syscalls():
    """Default deny, including file opens, sockets, fork/exec, and ptrace."""
    sec = ctypes.CDLL("libseccomp.so.2")
    signatures = {
        "seccomp_init": (ctypes.c_void_p, [ctypes.c_uint32]),
        "seccomp_attr_set": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32]),
        "seccomp_syscall_resolve_name": (ctypes.c_int, [ctypes.c_char_p]),
        "seccomp_rule_add": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint32,
                                            ctypes.c_int, ctypes.c_uint]),
        "seccomp_load": (ctypes.c_int, [ctypes.c_void_p]),
        "seccomp_release": (None, [ctypes.c_void_p]),
    }
    for name, (restype, argtypes) in signatures.items():
        fn = getattr(sec, name)
        fn.restype, fn.argtypes = restype, argtypes
    ctx = sec.seccomp_init(0x00050000 | errno.EPERM)  # SCMP_ACT_ERRNO(EPERM)
    if not ctx:
        raise RuntimeError("seccomp initialization failed")
    try:
        if sec.seccomp_attr_set(ctx, 4, 1) != 0:  # SCMP_FLTATR_CTL_TSYNC
            raise RuntimeError("seccomp thread synchronization unavailable")
        for name in (b"read", b"write", b"close", b"brk", b"mmap", b"munmap", b"mremap",
                     b"madvise", b"mprotect", b"futex", b"clock_gettime", b"gettimeofday",
                     b"rt_sigreturn", b"exit", b"exit_group"):
            nr = sec.seccomp_syscall_resolve_name(name)
            if nr < 0 or sec.seccomp_rule_add(ctx, 0x7FFF0000, nr, 0) != 0:  # SCMP_ACT_ALLOW
                raise RuntimeError("seccomp allow rule failed")
        # libseccomp sets NO_NEW_PRIVS by default before installing the filter.
        if sec.seccomp_load(ctx) != 0:
            raise RuntimeError("seccomp filter installation failed")
    finally:
        sec.seccomp_release(ctx)


BOOTSTRAP = r"""
(() => {
    'use strict';
    const bridge = globalThis.__omascope_bridge;
    if (!delete globalThis.__omascope_bridge) throw new Error('Bridge setup failed');
    const {parse, stringify} = JSON;
    const makeFunction = Function;
    const ErrorType = Error;
    for (const name of [
        'listRoots', 'listDir', 'findFiles', 'searchText', 'readLines', 'readDocument',
        'gitStatus', 'gitLog', 'gitDiff',
        'systemHealth', 'userServices', 'serviceLogs', 'readClipboard'
    ]) {
        Object.defineProperty(globalThis, name, {value: (args) => {
            const payload = stringify(args === undefined ? {} : args);
            if (payload === undefined || payload.length > 8192)
                throw new ErrorType('Invalid API arguments or argument byte limit exceeded');
            const reply = parse(bridge(name, payload));
            if (!reply.ok) throw new ErrorType(reply.error);
            return reply.value;
        }});
    }
    return (source) => {
        const run = makeFunction('"use strict";\n' + source);
        const value = run();
        if (value != null && typeof value.then === 'function')
            throw new ErrorType('Asynchronous results are not supported');
        const result = stringify(value);
        if (result === undefined && value !== undefined)
            throw new ErrorType('Result is not JSON serializable');
        return result === undefined ? 'null' : result;
    };
})()
"""


def _safe_js_error(exc):
    raw = str(exc).splitlines()[0] if str(exc) else ""
    clean = "".join(ch if 32 <= ord(ch) < 127 else " " for ch in raw).strip()
    if len(clean) > 200:
        clean = clean[:197] + "..."
    if not clean:
        return "JavaScript failed (exception, denied operation, or resource limit)"
    if "out of memory" in clean.lower() or "stack overflow" in clean.lower():
        return f"JavaScript failed ({clean}; resource limit)"
    return f"JavaScript failed: {clean}"


def main():
    rx, tx = sys.stdin.buffer, sys.stdout.buffer

    def emit(message):
        tx.write(frame(message))
        tx.flush()

    def host_call(name, payload):
        if len(payload.encode("utf-8")) > ARGS_BYTES:
            return dumps({"ok": False, "error": "API arguments exceed the byte limit"})
        emit({"call": name, "args": loads(payload)})
        return dumps(read_frame(rx))

    try:
        import quickjs

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        address_space = 256 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (address_space, address_space))
        resource.setrlimit(resource.RLIMIT_CPU, (2, 3))
        ctx = quickjs.Context()
        ctx.set_memory_limit(32 * 1024 * 1024)
        ctx.set_max_stack_size(256 * 1024)
        ctx.add_callable("__omascope_bridge", host_call)
        restrict_syscalls()
    except (ImportError, AttributeError, OSError, RuntimeError, ValueError):
        emit({"ok": False, "error": "QuickJS or Linux seccomp isolation unavailable"})
        return

    # User source is read only after the kernel filter is installed.
    try:
        run = ctx.eval(BOOTSTRAP)
        source = read_frame(rx)["code"]
        result = run(source)
        if len(result.encode("utf-8")) >= FRAME_BYTES:
            raise ValueError("output limit")
        emit({"ok": True, "value": loads(result)})
    except quickjs.JSException as exc:
        emit({"ok": False, "error": _safe_js_error(exc)})
    except (TypeError, ValueError, RecursionError, MemoryError):
        emit({"ok": False, "error": "JavaScript result is invalid or exceeds the output limit"})


if __name__ == "__main__":
    main()

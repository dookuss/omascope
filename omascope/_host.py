"""Opt-in read-only PC health, user systemd services, and Wayland clipboard."""

import json
import os
import re
import selectors
import shutil
import subprocess

DEFAULT_CAPABILITIES = {
    'git': True,
    'documents': True,
    'ocr': True,
    'health': False,
    'clipboard': False,
}
_CAP_BYTES = 4096
_UNIT_RE = re.compile(r'^[A-Za-z0-9@._:-]{1,128}$')
_SESSION_ENV_KEYS = (
    'XDG_RUNTIME_DIR',
    'DBUS_SESSION_BUS_ADDRESS',
    'WAYLAND_DISPLAY',
    'HYPRLAND_INSTANCE_SIGNATURE',
)


def _session_env():
    env = {'LANG': 'C.UTF-8'}
    for key in _SESSION_ENV_KEYS:
        val = os.environ.get(key)
        if val:
            env[key] = val
    return env


def _host_exec(argv, budget, b, ok=(0,), cap_bytes=None):
    budget.remaining()
    limit = b.CHILD_BYTES if cap_bytes is None else min(cap_bytes, b.CHILD_BYTES)
    try:
        with subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=_session_env(),
        ) as child:
            try:
                assert child.stdout is not None
                output = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    while selector.select(budget.remaining()):
                        remaining = limit - len(output)
                        if remaining <= 0:
                            raise b._Stop
                        data = os.read(child.stdout.fileno(), min(64 * 1024, remaining + 1))
                        if not data:
                            break
                        budget.child_bytes += len(data)
                        if len(output) + len(data) > limit or budget.child_bytes > b.CHILD_BYTES:
                            output.extend(data[:max(0, limit - len(output))])
                            raise b._Stop
                        output.extend(data)
                    else:
                        raise b._Stop
                if child.wait(timeout=budget.remaining()) not in ok:
                    b._fail('tool_failed', 'Local host status command could not complete.')
                return bytes(output)
            except subprocess.TimeoutExpired:
                raise b._Stop from None
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait()
    except OSError:
        b._fail('tool_failed', 'Local host status command could not be started.')


def load_capabilities(policy, home, b):
    raw_config_home = os.environ.get('XDG_CONFIG_HOME')
    config_home = raw_config_home if raw_config_home and raw_config_home.startswith('/') else home + '/.config'
    try:
        path = b._absolute(config_home + '/omascope/capabilities.json')
        with policy.pin(path) as fd:
            info = os.fstat(fd)
            data = b._bytes(fd, info, policy.budget, _CAP_BYTES) if b._regular(info) else None
    except FileNotFoundError:
        return dict(DEFAULT_CAPABILITIES)
    except (OSError, b._RequestError):
        b._fail('invalid_config', 'Could not safely read capabilities configuration.')
    try:
        if data is None:
            raise ValueError
        parsed = json.loads(data)
        if not isinstance(parsed, dict) or set(parsed) - set(DEFAULT_CAPABILITIES):
            raise ValueError
        merged = dict(DEFAULT_CAPABILITIES)
        for key, value in parsed.items():
            if type(value) is not bool:
                raise ValueError
            merged[key] = value
        return merged
    except (TypeError, ValueError, RecursionError):
        b._fail('invalid_config', 'Expected boolean flags in capabilities.json.')


def system_health(policy, home, caps, b):
    if not caps.get('health', False):
        b._fail('disabled', 'PC Health is disabled. Enable it in OmaScope -> Tools.')
    uptime_s = None
    try:
        with open('/proc/uptime', 'r', encoding='ascii') as f:
            uptime_s = int(float(f.read().split()[0]))
    except (OSError, ValueError, IndexError):
        pass

    load_avg = None
    try:
        with open('/proc/loadavg', 'r', encoding='ascii') as f:
            parts = f.read().split()
            load_avg = [round(float(x), 2) for x in parts[:3]]
    except (OSError, ValueError):
        pass

    mem = {}
    try:
        values = {}
        with open('/proc/meminfo', 'r', encoding='ascii') as f:
            for line in f:
                key, _, rest = line.partition(':')
                if key in ('MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree'):
                    values[key] = int(rest.split()[0])
        total = values.get('MemTotal', 0)
        avail = values.get('MemAvailable', 0)
        if total > 0:
            mem = {
                'totalMiB': round(total / 1024, 1),
                'availableMiB': round(avail / 1024, 1),
                'usedPct': round(((total - avail) / total) * 100, 1),
            }
    except (OSError, ValueError):
        pass

    disk = {}
    try:
        vfs = os.statvfs(home)
        total_b = vfs.f_frsize * vfs.f_blocks
        avail_b = vfs.f_frsize * vfs.f_bavail
        if total_b > 0:
            disk = {
                'totalGiB': round(total_b / (1024 ** 3), 1),
                'freeGiB': round(avail_b / (1024 ** 3), 1),
                'usedPct': round(((total_b - avail_b) / total_b) * 100, 1),
            }
    except OSError:
        pass

    workspaces = []
    hyprctl = shutil.which('hyprctl')
    if hyprctl and os.environ.get('HYPRLAND_INSTANCE_SIGNATURE'):
        try:
            raw = _host_exec([os.path.abspath(hyprctl), 'workspaces', '-j'], policy.budget, b, cap_bytes=64 * 1024)
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                for item in parsed[:20]:
                    if isinstance(item, dict):
                        workspaces.append({
                            'id': item.get('id'),
                            'name': str(item.get('name', ''))[:40],
                            'windows': item.get('windows', 0),
                        })
        except (b._RequestError, b._Stop, ValueError):
            pass

    return {
        'uptimeSeconds': uptime_s,
        'loadAvg': load_avg,
        'memory': mem,
        'diskHome': disk,
        'workspaces': workspaces,
    }


def user_services(policy, args, caps, b):
    if not caps.get('health', False):
        b._fail('disabled', 'PC Health is disabled. Enable it in OmaScope -> Tools.')
    limit = b._positive(args, 'limit', 50, b.ROW_LIMIT)
    failed_only = bool(args.get('failedOnly', False))
    filt = args.get('filter')
    if filt is not None and not b._safe_string(filt, 128):
        b._fail('invalid_argument', 'filter must be a safe string up to 128 bytes.')
    needle = filt.casefold() if filt else None

    tool = shutil.which('systemctl')
    if not tool:
        b._fail('tool_unavailable', 'systemctl is not on PATH.')
    cmd = [os.path.abspath(tool), '--user', 'list-units', '--type=service', '--all',
           '--no-pager', '--no-legend', '--plain']
    if failed_only:
        cmd.append('--state=failed')
    raw = _host_exec(cmd, policy.budget, b, ok=(0,))

    rows = []
    truncated = False
    for line in raw.decode('utf-8', errors='replace').splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4:
            continue
        unit, load, active, sub = parts[:4]
        desc = parts[4] if len(parts) > 4 else ''
        if needle and needle not in unit.casefold() and needle not in desc.casefold():
            continue
        if len(rows) >= limit:
            truncated = True
            break
        rows.append({
            'unit': unit,
            'load': load,
            'active': active,
            'sub': sub,
            'description': desc[:160],
        })
    return {'services': rows, 'truncated': truncated}


def service_logs(policy, args, caps, b):
    if not caps.get('health', False):
        b._fail('disabled', 'PC Health is disabled. Enable it in OmaScope -> Tools.')
    unit = args.get('unit')
    if not isinstance(unit, str) or not _UNIT_RE.match(unit) or unit.startswith('-'):
        b._fail('invalid_argument', 'unit must be a valid systemd service unit name.')
    count = b._positive(args, 'lines', 30, 100)

    tool = shutil.which('journalctl')
    if not tool:
        b._fail('tool_unavailable', 'journalctl is not on PATH.')
    raw = _host_exec(
        [os.path.abspath(tool), '--user', '-u', unit, '-n', str(count), '--no-pager', '-o', 'short-iso'],
        policy.budget, b, ok=(0,),
    )
    lines = []
    truncated = False
    for raw_line in raw.decode('utf-8', errors='replace').splitlines():
        if len(lines) >= count:
            truncated = True
            break
        if len(raw_line) > b.LINE_BYTES:
            truncated = True
            lines.append(raw_line[:b.LINE_BYTES])
        else:
            lines.append(raw_line)
    return {'unit': unit, 'lines': lines, 'truncated': truncated}


def read_clipboard(policy, args, caps, b):
    if not caps.get('clipboard', False):
        b._fail('disabled', 'Clipboard read is disabled. Enable it in OmaScope -> Tools.')
    max_chars = b._positive(args, 'maxChars', 4096, 16384)
    tool = shutil.which('wl-paste')
    if not tool:
        b._fail('tool_unavailable', 'wl-paste is not on PATH.')
    try:
        raw = _host_exec(
            [os.path.abspath(tool), '--no-newline', '--type', 'text/plain'],
            policy.budget, b, ok=(0, 1), cap_bytes=max_chars * 4 + 64,
        )
    except b._Stop:
        return {'text': '', 'bytes': 0, 'truncated': True}
    text = raw.decode('utf-8', errors='replace')
    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars]
    return {'text': text, 'bytes': len(raw), 'truncated': truncated}

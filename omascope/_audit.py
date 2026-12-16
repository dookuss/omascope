"""Bounded local activity ring buffer for Omarchy bar transparency."""

import json
import os
from pathlib import Path
import time

MAX_ENTRIES = 30


def _state_file():
    if os.environ.get('OMASCOPE_NO_AUDIT') == '1':
        return None
    home = os.environ.get('HOME', '')
    if not home or not home.startswith('/') or '/tmp/' in home or 'omascope-mcp-' in home:
        return None
    xdg_state = os.environ.get('XDG_STATE_HOME', '')
    base = Path(xdg_state) if xdg_state.startswith('/') else Path(home) / '.local' / 'state'
    return base / 'omascope' / 'activity.jsonl'


def record(tools, elapsed_ms, ok, error=''):
    path = _state_file()
    if path is None:
        return
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        entry = {
            'ts': int(time.time()),
            'tools': tools[:24],
            'calls': len(tools),
            'ms': round(elapsed_ms, 1),
            'ok': bool(ok),
        }
        if error:
            entry['error'] = str(error)[:120]
        existing = []
        if path.is_file() and not path.is_symlink():
            existing = path.read_text(encoding='utf-8', errors='ignore').splitlines()[-(MAX_ENTRIES - 1):]
        existing.append(json.dumps(entry, ensure_ascii=True, separators=(',', ':')))
        tmp = path.with_suffix('.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                out.write('\n'.join(existing) + '\n')
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, path)
    except OSError:
        pass

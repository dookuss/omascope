#!/usr/bin/env python3
"""The native panel's stdlib-only adapter for the backend roots file and repo toggles."""

import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time

MAX_ROOTS = 32  # Match the backend's config input limits.
MAX_CONFIG_BYTES = 32 * 1024
MAX_WORKSPACES = 16
MAX_PINNED = 32
MAX_DISCOVERED = 200
DEFAULT_CAPABILITIES = {
    "git": True,
    "documents": True,
    "ocr": True,
    "health": False,
    "clipboard": False,
}

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
try:
    from omascope.backend import _private_path as _backend_private_path
except Exception:
    def _backend_private_path(_path):
        return False


def folder(value):
    if not isinstance(value, str):
        raise ValueError("Enter one absolute folder path per line, starting with /.")
    if value == "~" or value.startswith("~/"):
        value = str(Path.home()) + value[1:]
    if not value.startswith("/"):
        raise ValueError("Enter one absolute folder path per line, starting with /.")
    if any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value):
        raise ValueError("Folder paths cannot contain control characters.")
    if len(value.encode("utf-8")) > 4096 or ".." in value.split("/"):
        raise ValueError("Folder paths must fit in 4096 bytes and cannot contain '..' components.")
    return Path(value)


def _validate_existing_dir(value, *, forbid_private=False):
    try:
        chosen = folder(value)
        resolved = chosen.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Folder unavailable: {value}") from exc
    if not resolved.is_dir():
        raise ValueError(f"Not a folder: {value}")
    if chosen != resolved:
        raise ValueError(f"Use the real folder path instead of an alias: {value}")
    if resolved == Path("/"):
        raise ValueError("Choose a narrower folder. Set / manually only if you intend system-wide access.")
    absolute = str(resolved)
    if forbid_private and _backend_private_path(absolute):
        raise ValueError(f"Excluded by backend privacy policy: {absolute}")
    return absolute


def _read_regular_json(path, max_bytes):
    if path.resolve() != path:
        raise ValueError("The backend requires a config path without symlinks.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Config must be a regular file without other links.")
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("Config file is too large.")
    return raw, json.loads(raw)


def _atomic_write(path, data):
    if path.resolve() != path:
        raise ValueError("The backend requires a config path without symlinks.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)


def load(path):
    try:
        raw, data = _read_regular_json(path, MAX_CONFIG_BYTES)
    except FileNotFoundError:
        return None, [str(Path.home())]
    if not isinstance(data, dict) or set(data) != {"roots"} or not isinstance(data["roots"], list):
        raise ValueError('Expected an object containing only a "roots" array.')
    if len(data["roots"]) > MAX_ROOTS:
        raise ValueError(f"Use no more than {MAX_ROOTS} search folders.")
    for value in data["roots"]:
        folder(value)
    return hashlib.sha256(raw).hexdigest(), data["roots"]


def _default_workspaces():
    projects = Path.home() / "Projects"
    try:
        if projects.is_dir() and not projects.is_symlink() and projects.resolve() == projects:
            return [str(projects)]
    except OSError:
        pass
    return []


def load_ui(ui_path):
    try:
        _, data = _read_regular_json(ui_path, MAX_CONFIG_BYTES)
    except (FileNotFoundError, OSError, ValueError):
        return {"workspaces": _default_workspaces(), "pinned": []}
    if not isinstance(data, dict):
        return {"workspaces": _default_workspaces(), "pinned": []}
    workspaces = data.get("workspaces")
    pinned = data.get("pinned")
    clean_ws = []
    if isinstance(workspaces, list):
        for item in workspaces[:MAX_WORKSPACES]:
            if isinstance(item, str) and item.startswith("/") and item not in clean_ws:
                clean_ws.append(item)
    else:
        clean_ws = _default_workspaces()
    clean_pinned = []
    if isinstance(pinned, list):
        for item in pinned[:MAX_PINNED]:
            if isinstance(item, str) and item.startswith("/") and item not in clean_pinned:
                clean_pinned.append(item)
    return {"workspaces": clean_ws, "pinned": clean_pinned}


def save_ui(ui_path, state):
    data = json.dumps({"workspaces": state["workspaces"][:MAX_WORKSPACES],
                       "pinned": state["pinned"][:MAX_PINNED]}, ensure_ascii=False, indent=2) + "\n"
    if len(data.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise ValueError("UI config is too large.")
    _atomic_write(ui_path, data)


def load_capabilities(cap_path):
    try:
        _, data = _read_regular_json(cap_path, 4096)
    except FileNotFoundError:
        return dict(DEFAULT_CAPABILITIES)
    if not isinstance(data, dict) or set(data) - set(DEFAULT_CAPABILITIES):
        raise ValueError("Invalid capabilities.json format.")
    merged = dict(DEFAULT_CAPABILITIES)
    for key, value in data.items():
        if type(value) is not bool:
            raise ValueError(f"Capability {key} must be boolean.")
        merged[key] = value
    return merged


def set_capability(cap_path, key, enabled):
    if key not in DEFAULT_CAPABILITIES or type(enabled) is not bool:
        raise ValueError("Unknown capability or non-boolean value.")
    caps = load_capabilities(cap_path)
    caps[key] = enabled
    data = json.dumps(caps, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(cap_path, data)


def _activity_path():
    xdg_state = os.environ.get("XDG_STATE_HOME", "")
    base = Path(xdg_state) if xdg_state.startswith("/") else Path.home() / ".local" / "state"
    return base / "omascope" / "activity.jsonl"


def load_activity():
    path = _activity_path()
    try:
        if not path.is_file() or path.is_symlink():
            return []
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()[-12:]
    except OSError:
        return []
    entries = []
    for raw in reversed(lines):
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        ts = int(item.get("ts", 0))
        stamp = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else ""
        tools = item.get("tools") if isinstance(item.get("tools"), list) else []
        uniq = list(dict.fromkeys(str(t) for t in tools))
        entries.append({
            "time": stamp,
            "tools": ", ".join(uniq[:4]) + ("…" if len(uniq) > 4 else "") if uniq else "eval",
            "calls": int(item.get("calls", len(tools))),
            "ms": item.get("ms", 0),
            "ok": bool(item.get("ok", True)),
            "error": str(item.get("error", ""))[:80],
        })
    return entries


def clear_activity():
    path = _activity_path()
    try:
        if path.is_file() and not path.is_symlink():
            path.unlink()
    except OSError:
        pass


def discover_repos(roots, explicit, ui_state):
    active = set(roots) if explicit else set()
    seen = set()
    repos = []

    for ws in ui_state["workspaces"]:
        ws_path = Path(ws)
        try:
            if not ws_path.is_dir() or ws_path.is_symlink() or ws_path.resolve() != ws_path:
                continue
            with os.scandir(ws_path) as it:
                for entry in it:
                    if len(repos) >= MAX_DISCOVERED:
                        break
                    if entry.name.startswith("."):
                        continue
                    try:
                        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                            continue
                        entry_path = Path(entry.path)
                        real = str(entry_path.resolve(strict=True))
                        if real != entry.path or real in seen:
                            continue
                        seen.add(real)
                        repos.append({
                            "name": entry.name,
                            "path": real,
                            "parent": str(ws_path),
                            "source": "workspace",
                            "isGit": (entry_path / ".git").exists(),
                            "enabled": real in active,
                            "blocked": bool(_backend_private_path(real)),
                        })
                    except OSError:
                        continue
        except OSError:
            continue

    custom_candidates = (list(roots) if explicit else []) + list(ui_state["pinned"])
    for extra in custom_candidates:
        if extra in seen:
            continue
        seen.add(extra)
        extra_path = Path(extra)
        try:
            is_git = extra_path.is_dir() and (extra_path / ".git").exists()
        except OSError:
            is_git = False
        repos.append({
            "name": extra_path.name or extra,
            "path": extra,
            "parent": str(extra_path.parent),
            "source": "custom",
            "isGit": is_git,
            "enabled": extra in active,
            "blocked": bool(_backend_private_path(extra)),
        })

    repos.sort(key=lambda item: (item["blocked"], item["source"] != "custom",
                                 item["name"].casefold(), item["path"]))
    return repos


def save(path, roots, revision):
    # Validate all chosen paths before changing the previous policy.
    if not isinstance(roots, list):
        raise ValueError("Expected a list of folder paths.")
    checked = []
    for value in roots:
        absolute = _validate_existing_dir(value)
        if absolute not in checked:
            checked.append(absolute)
    if len(checked) > MAX_ROOTS:
        raise ValueError(f"Use no more than {MAX_ROOTS} search folders.")
    data = json.dumps({"roots": checked}, ensure_ascii=False, indent=2) + "\n"
    if len(data.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise ValueError("Scope config is too large.")
    if path.resolve() != path:
        raise ValueError("The backend requires a config path without symlinks.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            if load(path)[0] != revision:
                raise ValueError("Scopes changed elsewhere. Reload before saving.")
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)


def toggle(path, target, enabled, revision):
    cur_rev, cur_roots = load(path)
    if cur_rev != revision:
        raise ValueError("Scopes changed elsewhere. Reload before saving.")
    updated = [] if cur_rev is None else list(cur_roots)
    if enabled:
        absolute = _validate_existing_dir(target, forbid_private=True)
        if absolute not in updated:
            updated.append(absolute)
    else:
        absolute = str(folder(target))
        updated = [item for item in updated if item != absolute]
    save(path, updated, revision)


def add_custom(path, ui_path, target, revision):
    absolute = _validate_existing_dir(target, forbid_private=True)
    toggle(path, absolute, True, revision)
    ui_state = load_ui(ui_path)
    if absolute not in ui_state["pinned"]:
        ui_state["pinned"].append(absolute)
        save_ui(ui_path, ui_state)


def connection():
    launcher = Path(__file__).resolve().with_name("omascope-stdio")

    template = {
        "local": {"command": str(launcher), "args": []},
        "ssh": {"command": "ssh", "args": ["-T", "-o", "BatchMode=yes", "search-host",
                                           "exec '/absolute/path/on/remote/repo/scripts/omascope-stdio'"]},
    }
    return {key: json.dumps({"omascope": value}, ensure_ascii=False, indent=2)
            for key, value in template.items()}


def main(argv):
    xdg_home = os.environ.get("XDG_CONFIG_HOME", "")
    config_home = Path(xdg_home) if xdg_home.startswith("/") else Path.home() / ".config"
    config_dir = config_home / "omascope"
    path = config_dir / "config.json"
    ui_path = config_dir / "ui.json"
    cap_path = config_dir / "capabilities.json"
    result: dict[str, object] = {"path": str(path), **connection()}
    try:
        if argv == ["status"]:
            pass
        elif len(argv) == 2 and argv[0] == "save":
            payload = json.loads(argv[1])
            save(path, payload["roots"], payload["revision"])
        elif len(argv) == 2 and argv[0] == "toggle":
            payload = json.loads(argv[1])
            toggle(path, payload["path"], bool(payload["enabled"]), payload["revision"])
        elif len(argv) == 2 and argv[0] == "add-custom":
            payload = json.loads(argv[1])
            add_custom(path, ui_path, payload["path"], payload["revision"])
        elif len(argv) == 2 and argv[0] == "clear":
            payload = json.loads(argv[1])
            save(path, [], payload["revision"])
        elif len(argv) == 2 and argv[0] == "set-capability":
            payload = json.loads(argv[1])
            set_capability(cap_path, payload["key"], payload["enabled"])
        elif argv == ["clear-activity"]:
            clear_activity()
        else:
            raise ValueError("Expected status, save, toggle, add-custom, clear, set-capability, or clear-activity.")
        revision, roots = load(path)
        explicit = revision is not None
        ui_state = load_ui(ui_path)
        result.update(
            revision=revision,
            roots=roots,
            explicit=explicit,
            workspaces=ui_state["workspaces"],
            repos=discover_repos(roots, explicit, ui_state),
            capabilities=load_capabilities(cap_path),
            activity=load_activity(),
        )
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        result["error"] = str(exc)
    print(json.dumps(result))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

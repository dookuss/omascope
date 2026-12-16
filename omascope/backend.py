"""Bounded Linux local-file operations for Code Mode and native callers."""

from collections import defaultdict, deque
from contextlib import closing, contextmanager
import ctypes
from dataclasses import dataclass, field
import errno
import io
import json
import os
import re
import resource
import selectors
import shutil
import stat
import subprocess
import tempfile
import time
from typing import IO, NoReturn


TIME_LIMIT = 3.0
ENTRY_LIMIT = 12_000
MOUNT_LIMIT = 12_000
DEPTH_LIMIT = 32
FILE_BYTES = 1024 * 1024
TOTAL_BYTES = 16 * FILE_BYTES
RESPONSE_BYTES = 64 * 1024
CHILD_BYTES = 512 * 1024
LINE_BYTES = 2048
BATCH_SIZE = 256
ROOT_LIMIT = 32
CONFIG_BYTES = 32 * 1024
ROW_LIMIT = 200

_LOCAL_FS = frozenset('apfs bcachefs btrfs exfat ext2 ext3 ext4 f2fs hfs hfsplus iso9660 jfs '
                      'msdos nilfs2 ntfs ntfs3 overlay reiserfs squashfs udf vfat xfs zfs'.split())
_PRIVATE_NAMES = frozenset('''
    .aws .azure .bitcoin .cache .claude .codex .docker .gemini .gnupg .hermes .kube .mozilla
    .npm .oci .password-store .pki .signal .ssh .terraform .thunderbird .vault
    .venv .git .hg .svn .localstate __pycache__ 1password bitwarden brave-browser
    cache caches cachedir cachestorage chromium code-cache cookies credentials firefox
    gcloud gh google-chrome keychain keychains keyring keyrings librewolf
    lost+found node_modules pass password-store postgresql secrets signal-desktop
    staff-private telegramdesktop vault vaults wallets wireguard
    auth.json authorized_keys credentials.json history.jsonl known_hosts login-data logins.json
    fish_history fish_variables machine-id mimeapps.cache passwd- psql_history sam security
    shadow shadow- gshadow
    rclone.conf .rclone.conf .bash_history .boto .dockercfg .envrc .git-credentials .netrc
    .npmrc .pgpass .psql_history .pypirc .python_history .s3cfg
    .rediscli_history .sqlite_history .wget-hsts .zsh_history
'''.split())
_PRIVATE_EXT = ('.age', '.db', '.db3', '.dbf', '.dump', '.duckdb', '.gpg', '.jks', '.kdbx',
                '.key', '.keystore', '.mobileprovision', '.mdb', '.accdb', '.ovpn', '.p12',
                '.p7b', '.p8', '.pem', '.pgdump', '.pgp', '.pfx', '.pkcs12', '.rdb', '.sqlite',
                '.sqlite3', '.tfstate')
_PRIVATE_PATHS = ('/dev', '/proc', '/sys', '/run', '/root', '/var/cache', '/var/lib/containers',
                  '/var/lib/docker', '/var/lib/libvirt', '/var/lib/machines', '/var/lib/mysql',
                  '/var/lib/redis', '/var/spool', '/etc/NetworkManager/system-connections',
                  '/etc/openvpn', '/etc/ppp', '/etc/ssh', '/etc/ssl/private')
_PRIVATE_PATH_RE = re.compile(
    '^(?:' + '|'.join(re.escape(p.casefold()) for p in _PRIVATE_PATHS) + r')(?:/|$)'
)
_PRIVATE_COMPONENT_RE = re.compile(
    r'(?:^|[._ -])(?:vaults?|secrets?|tokens?|credentials?|passwords?|private|'
    r'financ(?:e|ial)|brokerage|restricted)(?:$|[._ -])'
    r'|\.env$'
    r'|^(?:\.env\.|id_rsa|id_dsa|id_ecdsa|id_ed25519|secret-service)'
    r'|(?:' + '|'.join(re.escape(ext) for ext in _PRIVATE_EXT) + r')(?:$|[.-])'
)
_CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f-\x9f]')
_NON_TEXT = frozenset('''
    7z a apk avif bin bmp bz2 class deb dll doc docm docx epub exe flac gif gz heic ico
    jar jpeg jpg lz lz4 mov mp3 mp4 msi odb odg odp ods odt ogg otf pdf png ppt pptm
    pptx rar rpm rtf so svgz tar tgz tif tiff ttf wav webm webp woff woff2 xls xlsb xlsm
    xlsx xz zip zst
'''.split())
_EXT_TOKEN = re.compile(r'^[a-z0-9_+.-]{1,32}$')
_UNESCAPE = re.compile(rb'\\([0-7]{3})')
_BINARY_CONTROL = re.compile(rb'[\x00-\x08\x0b\x0e-\x1f\x7f]')
_PATH_FLAGS = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
_AT_EMPTY_PATH = 0x1000
_STATX_BASIC_STATS = 0x07FF
_STATX_MNT_ID = 0x1000
_PRIVATE_PREFIX_PARENTS = frozenset(('/', '/var', '/var/lib', '/etc', '/etc/networkmanager', '/etc/ssl'))


class _StatxTimestamp(ctypes.Structure):
    _fields_ = [('tv_sec', ctypes.c_int64), ('tv_nsec', ctypes.c_uint32), ('__reserved', ctypes.c_int32)]


class _Statx(ctypes.Structure):
    _fields_ = [
        ('stx_mask', ctypes.c_uint32), ('stx_blksize', ctypes.c_uint32),
        ('stx_attributes', ctypes.c_uint64), ('stx_nlink', ctypes.c_uint32),
        ('stx_uid', ctypes.c_uint32), ('stx_gid', ctypes.c_uint32),
        ('stx_mode', ctypes.c_uint16), ('__spare0', ctypes.c_uint16),
        ('stx_ino', ctypes.c_uint64), ('stx_size', ctypes.c_uint64),
        ('stx_blocks', ctypes.c_uint64), ('stx_attributes_mask', ctypes.c_uint64),
        ('stx_atime', _StatxTimestamp), ('stx_btime', _StatxTimestamp),
        ('stx_ctime', _StatxTimestamp), ('stx_mtime', _StatxTimestamp),
        ('stx_rdev_major', ctypes.c_uint32), ('stx_rdev_minor', ctypes.c_uint32),
        ('stx_dev_major', ctypes.c_uint32), ('stx_dev_minor', ctypes.c_uint32),
        ('stx_mnt_id', ctypes.c_uint64), ('stx_dio_mem_align', ctypes.c_uint32),
        ('stx_dio_offset_align', ctypes.c_uint32), ('__spare3', ctypes.c_uint64 * 12),
    ]


try:
    _LIBC = ctypes.CDLL('libc.so.6', use_errno=True)
    _STATX_FN = _LIBC.statx
    _STATX_FN.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.POINTER(_Statx)]
    _STATX_FN.restype = ctypes.c_int
except (OSError, AttributeError):
    _STATX_FN = None


def _fd_mnt_id(fd):
    if _STATX_FN is not None:
        stx = _Statx()
        if _STATX_FN(fd, b'', _AT_EMPTY_PATH, _STATX_MNT_ID, ctypes.byref(stx)) == 0 and (stx.stx_mask & _STATX_MNT_ID):
            return stx.stx_mnt_id
    try:
        with open(f'/proc/self/fdinfo/{fd}', 'rb') as info:
            for line in info:
                if line.startswith(b'mnt_id:'):
                    return int(line.split()[1])
    except FileNotFoundError:
        pass
    return None


class _RequestError(Exception):
    pass


class _Stop(Exception):
    """Work budget exhausted; keep any results already accepted."""


@dataclass
class _Budget:
    deadline: float = field(default_factory=lambda: time.monotonic() + TIME_LIMIT)
    entries: int = 0
    input_bytes: int = 0
    child_bytes: int = 0
    truncated: bool = False

    def remaining(self):
        delta = self.deadline - time.monotonic()
        if delta <= 0:
            raise _Stop
        return delta

    def visit(self):
        self.remaining()
        self.entries += 1
        if self.entries > ENTRY_LIMIT:
            raise _Stop


def _fail(code, message) -> NoReturn:
    raise _RequestError(code, message)


def _inside(path, root):
    return root == '/' or path == root or path.startswith(root + '/')


def _safe_string(text, max_bytes):
    if not isinstance(text, str) or not text or len(text) > max_bytes:
        return False
    if _CONTROL_CHARS.search(text):
        return False
    try:
        return len(text.encode('utf-8')) <= max_bytes
    except UnicodeError:
        return False


def _absolute(raw, base=None, home=None):
    if not _safe_string(raw, 4096) or '..' in raw.split('/'):
        _fail('invalid_argument', 'Expected a path without traversal or control characters.')
    if home and (raw == '~' or raw.startswith('~/')):
        raw = home + '/' + raw[2:]
    if not raw.startswith('/'):
        if base is None:
            _fail('invalid_argument', 'Expected an absolute path or a single active root.')
        raw = base + '/' + raw
    path = '/' + '/'.join(part for part in raw.split('/') if part not in ('', '.'))
    if not _safe_string(path, 4096):
        _fail('invalid_argument', 'Path is too long.')
    return path


def _private_path(path):
    lowered = path.casefold()
    if _PRIVATE_PATH_RE.match(lowered):
        return True
    for part in lowered.split('/'):
        if part and (part in _PRIVATE_NAMES or _PRIVATE_COMPONENT_RE.search(part)):
            return True
    return False


_DEFAULT_PRIVATE_PATH = _private_path


def _mount_text(raw):
    return os.fsdecode(_UNESCAPE.sub(lambda m: bytes([int(m[1], 8)]), raw))


class _Policy:
    def __init__(self, budget):
        self.budget = budget
        self.local = set()
        self.blocked = set()
        self.mounts = {}
        try:
            with open('/proc/self/mountinfo', 'rb') as info:
                for index, line in enumerate(iter(lambda: info.readline(64 * 1024 + 1), b'')):
                    budget.remaining()
                    if index >= MOUNT_LIMIT or len(line) > 64 * 1024:
                        raise _Stop
                    before, after = line.split(b' - ', 1)
                    mount_id, _, _, root, point, *_ = before.split()
                    fs, _, options = after.split()
                    path, root = _mount_text(point), _mount_text(root)
                    mount_id = int(mount_id)
                    btrfs_root = fs == b'btrfs' and any(
                        opt.startswith(b'subvol=') and _mount_text(opt[7:]) == root
                        for opt in options.split(b',')
                    )
                    self.mounts[mount_id] = path
                    if fs.decode('ascii') in _LOCAL_FS and (root == '/' or btrfs_root) and not _private_path(root):
                        self.local.add(mount_id)
                    else:
                        self.blocked.add(path)
        except (OSError, ValueError, UnicodeError):
            _fail('unavailable', 'Could not establish a local filesystem boundary.')
        self._block_all = '/' in self.blocked
        non_root = sorted((p for p in self.blocked if p != '/'), key=len, reverse=True)
        self._blocked_re = (
            re.compile('^(?:' + '|'.join(re.escape(p) for p in non_root) + r')(?:/|$)')
            if non_root else None
        )

    def allowed_path(self, path):
        if self._block_all or not _safe_string(path, 4096) or _private_path(path):
            return False
        # Check known mount points before touching a child (important for network/automount).
        if self._blocked_re is not None and self._blocked_re.match(path):
            return False
        return True

    def allowed_child(self, directory, name, path):
        """Fast check for a direct child of an already-validated parent directory."""
        if _private_path is not _DEFAULT_PRIVATE_PATH:
            return self.allowed_path(path)
        if self._block_all or len(path) > 4096 or not _safe_string(name, 4096):
            return False
        if len(path.encode('utf-8')) > 4096:
            return False
        lowered_name = name.casefold()
        if lowered_name in _PRIVATE_NAMES or _PRIVATE_COMPONENT_RE.search(lowered_name):
            return False
        if directory.casefold() in _PRIVATE_PREFIX_PARENTS and _PRIVATE_PATH_RE.match(path.casefold()):
            return False
        if self._blocked_re is not None and self._blocked_re.match(path):
            return False
        return True

    def check_fd(self, fd, path):
        mount_id = _fd_mnt_id(fd)
        if mount_id is not None and mount_id in self.local and _inside(path, self.mounts[mount_id]):
            return
        raise PermissionError(errno.EACCES, 'Disallowed filesystem')

    @contextmanager
    def pin(self, path):
        """Open each component without following links; pin the exact leaf inode."""
        if not self.allowed_path(path):
            raise PermissionError(errno.EACCES, 'Disallowed path')
        fd = os.open('/', _PATH_FLAGS | os.O_DIRECTORY)
        try:
            at = '/'
            self.check_fd(fd, at)
            for part in path.split('/')[1:]:
                if not part:
                    continue
                self.budget.remaining()
                new = os.open(part, _PATH_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = new
                at = os.path.join(at, part)
                self.check_fd(fd, at)
            yield fd
        finally:
            os.close(fd)


def _reopen(fd):
    # This is the kernel descriptor link for an already checked inode, not a user symlink.
    return os.open(f'/proc/self/fd/{fd}', os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _bytes(fd, info, budget, cap):
    if info.st_size > cap:
        return None
    budget.remaining()
    if budget.input_bytes + info.st_size > TOTAL_BYTES:
        raise _Stop
    data = bytearray()
    with os.fdopen(_reopen(fd), 'rb', buffering=0) as file:
        while len(data) <= cap:
            budget.remaining()
            remaining = TOTAL_BYTES - budget.input_bytes
            if not remaining:
                raise _Stop
            chunk = file.read(min(64 * 1024, cap + 1 - len(data), remaining))
            budget.input_bytes += len(chunk)
            if not chunk:
                return bytes(data)
            data.extend(chunk)
    return None


def _roots(policy, home):
    """Return None only when no config exists; an empty list is explicit."""
    raw_config_home = os.environ.get('XDG_CONFIG_HOME')
    config_home = raw_config_home if raw_config_home and raw_config_home.startswith('/') else home + '/.config'
    try:
        path = _absolute(config_home + '/omascope/config.json')
        with policy.pin(path) as fd:
            try:
                info = os.fstat(fd)
                data = _bytes(fd, info, policy.budget, CONFIG_BYTES) if _regular(info) else None
            except FileNotFoundError as error:
                # The config was pinned; a failed reopen must not broaden scope.
                raise PermissionError from error
    except FileNotFoundError:
        return None
    except (OSError, _RequestError):
        _fail('invalid_config', 'Could not safely read the configured folder list.')
    try:
        if data is None:
            raise ValueError
        config = json.loads(data)
        if not isinstance(config, dict) or set(config) != {'roots'}:
            raise ValueError
        roots = config['roots']
        if not isinstance(roots, list) or len(roots) > ROOT_LIMIT:
            raise ValueError
        candidates = list(dict.fromkeys(_absolute(root) for root in roots))
    except (TypeError, KeyError, ValueError, RecursionError, _RequestError):
        _fail('invalid_config', 'Expected a bounded roots array of absolute directories.')
    return [root for root in candidates if not any(
        other != root and _inside(root, other) for other in candidates
    )]


def _select(policy, home, scope):
    roots = _roots(policy, home)
    if roots is None:
        roots = ['/'] if scope == 'system' else [home]
    if scope not in (None, 'home', 'system'):
        path = _absolute(scope, home=home)
        if not any(_inside(path, root) for root in roots):
            _fail('outside_scope', 'The selected directory is outside active roots.')
        roots = [path]
    for root in roots:
        try:
            with policy.pin(root) as fd:
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise NotADirectoryError
                os.close(_reopen(fd))
        except OSError:
            _fail('not_available', 'An active root is not an accessible allowed directory.')
    return roots


def _walk(policy, roots, *, file_filter=None):
    """Breadth-first, visible-first traversal keeping every opened inode pinned."""
    budget = policy.budget
    visible_q = deque()
    hidden_q = deque()
    for root in roots:
        visible_q.append((root, root, 0, False))
    while visible_q or hidden_q:
        root, directory, depth, in_hidden = visible_q.popleft() if visible_q else hidden_q.popleft()
        try:
            with policy.pin(directory) as fd:
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    continue
                read_fd = _reopen(fd)
                try:
                    with os.scandir(read_fd) as entries:
                        for item in entries:
                            budget.visit()
                            name = item.name
                            path = '/' + name if directory == '/' else directory + '/' + name
                            if not policy.allowed_child(directory, name, path):
                                continue
                            try:
                                if item.is_symlink():
                                    continue
                                is_dir = item.is_dir(follow_symlinks=False)
                                if not is_dir:
                                    if not item.is_file(follow_symlinks=False):
                                        continue
                                    rel = path[len(root):].lstrip('/') if root != '/' else path.lstrip('/')
                                    if file_filter is not None and not file_filter(path, rel):
                                        continue
                            except OSError:
                                continue
                            try:
                                child = os.open(name, _PATH_FLAGS, dir_fd=read_fd)
                                try:
                                    policy.check_fd(child, path)
                                    info = os.fstat(child)
                                    if stat.S_ISDIR(info.st_mode):
                                        if depth < DEPTH_LIMIT:
                                            is_hidden = in_hidden or name.startswith('.')
                                            (hidden_q if is_hidden else visible_q).append((root, path, depth + 1, is_hidden))
                                        else:
                                            budget.truncated = True
                                    elif _regular(info):
                                        rel = path[len(root):].lstrip('/') if root != '/' else path.lstrip('/')
                                        yield path, rel, child, info
                                finally:
                                    os.close(child)
                            except OSError:
                                continue
                finally:
                    os.close(read_fd)
        except OSError:
            policy.budget.truncated = True


def _apply_rlimits(rlimits: dict[int, int] | None):
    merged = {resource.RLIMIT_CORE: 0}
    if rlimits:
        merged.update(rlimits)

    def _apply():
        for res, limit in merged.items():
            cur_soft, cur_hard = resource.getrlimit(res)
            hard = limit if cur_hard == resource.RLIM_INFINITY else min(limit, cur_hard)
            soft = hard if cur_soft == resource.RLIM_INFINITY else min(hard, cur_soft)
            resource.setrlimit(res, (soft, hard))

    return _apply


def _exec(argv, budget, *, stdin: int | IO[bytes] = subprocess.DEVNULL, cwd=None, ok=(0,),
          max_bytes: int | None = None, rlimits: dict[int, int] | None = None,
          extra_env: dict[str, str] | None = None) -> bytes:
    budget.remaining()
    if max_bytes is not None and max_bytes <= 0:
        raise _Stop
    env = {'LANG': 'C.UTF-8'}
    if extra_env:
        env.update(extra_env)
    try:
        # No shell, inherited ripgrep config, user ignore rules, or stderr disclosure.
        with subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              cwd=cwd, env=env, preexec_fn=_apply_rlimits(rlimits)) as child:
            try:
                assert child.stdout is not None
                output = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    while selector.select(budget.remaining()):
                        remaining = (
                            (CHILD_BYTES - budget.child_bytes)
                            if max_bytes is None
                            else (max_bytes - len(output))
                        )
                        data = os.read(child.stdout.fileno(), min(64 * 1024, max(0, remaining) + 1))
                        if not data:
                            break
                        if max_bytes is None:
                            budget.child_bytes += len(data)
                            if budget.child_bytes > CHILD_BYTES:
                                raise _Stop
                        elif len(output) + len(data) > max_bytes:
                            raise _Stop
                        output.extend(data)
                    else:
                        raise _Stop
                if child.wait(timeout=budget.remaining()) not in ok:
                    _fail('tool_failed', 'A local search tool could not complete the request.')
                return bytes(output)
            except subprocess.TimeoutExpired:
                raise _Stop from None
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait()
    except OSError:
        _fail('tool_failed', 'A local search tool could not be started.')


def _find_batch(tool, query, batch, budget):
    names = defaultdict(list)
    for token, path in batch:
        names[token].append(path)
    # fd is a name matcher only. Even its traversal and ignore-file handling are confined
    # to these private, empty placeholders; it never enumerates the original directories.
    with tempfile.TemporaryDirectory(prefix='omascope-') as directory:
        for name in names:
            budget.remaining()
            open(os.path.join(directory, name), 'xb').close()
        raw = _exec([tool, '--fixed-strings', '--ignore-case', '--hidden', '--no-ignore',
                     '--type', 'f', '--max-depth', '1', '--threads', '1', '--print0',
                     '--color', 'never', '--', query], budget, cwd=directory)
    matches = raw.split(b'\0')
    if matches.pop():
        _fail('tool_failed', 'Invalid local filename search output.')
    seen = set()
    for match in matches:
        # fd can retain './' for dash-leading names even when asked to strip it.
        name = os.fsdecode(match.removeprefix(b'./'))
        if name not in names:
            _fail('tool_failed', 'Invalid local filename search output.')
        for path in names[name]:
            if path not in seen:
                seen.add(path)
                yield {'path': path}


def _parse_exts(raw):
    if raw is None:
        return None
    if not _safe_string(raw, 128):
        _fail('invalid_argument', 'ext must be a comma-separated list of file extensions.')
    exts = set()
    for part in raw.split(','):
        token = part.strip().lstrip('.').casefold()
        if not token or not _EXT_TOKEN.match(token):
            _fail('invalid_argument', 'ext must contain only simple file extension tokens.')
        exts.add(token)
    return frozenset(exts)


def _parse_path_contains(raw):
    if raw is None:
        return None
    if not _safe_string(raw, 256):
        _fail('invalid_argument', 'pathContains must be a nonempty string of at most 256 UTF-8 bytes.')
    return raw.casefold()


def _matches_filters(path, exts, path_filter):
    if path_filter is not None and path_filter not in path.casefold():
        return False
    if exts is not None:
        ext = os.path.splitext(os.path.basename(path).casefold())[1].lstrip('.')
        if not ext or ext not in exts:
            return False
    return True


def _candidate_token(rel, ascii_needle):
    """Return the path component to test with fd (basename first, then ancestor dir names)."""
    parts = rel.split('/')
    basename = parts[-1]
    if ascii_needle is None:
        return basename
    if not basename.isascii() or ascii_needle in basename.lower():
        return basename
    for part in reversed(parts[:-1]):
        if part and (not part.isascii() or ascii_needle in part.lower()):
            return part
    return None


def _find(files, tool, query, budget, *, exts=None, path_filter=None):
    batch = []
    ascii_needle = query.lower() if query.isascii() else None
    while True:
        try:
            path, rel, fd, _ = next(files)
        except StopIteration:
            break
        except _Stop:
            budget.truncated = True
            break
        if not _matches_filters(path, exts, path_filter):
            continue
        # An ASCII-only literal can only fail this check when both strings are ASCII.
        # Defer all Unicode folding (e.g. long s vs. s) to fd.
        token = _candidate_token(rel, ascii_needle)
        if token is None:
            continue
        try:
            os.close(_reopen(fd))
        except OSError:
            continue
        batch.append((token, path))
        if len(batch) == BATCH_SIZE:
            yield from _find_batch(tool, query, batch, budget)
            batch.clear()
    if batch:
        yield from _find_batch(tool, query, batch, budget)


def _text(path, fd, info, budget):
    ext = os.path.splitext(os.path.basename(path).casefold())[1].lstrip('.')
    if ext and ext in _NON_TEXT:
        return None, None, 'unsupported_format'
    data = _bytes(fd, info, budget, FILE_BYTES)
    if data is None:
        return None, None, 'file_too_large'
    if _BINARY_CONTROL.search(data):
        return None, None, 'unsupported_format'
    try:
        text = data.decode('utf-8')
    except UnicodeError:
        return None, None, 'unsupported_format'
    return data, text, None


def _snippet(content, budget, *, query=None, offset=0):
    if offset > 0:
        text = content.decode('utf-8', errors='replace')
        sliced = text[offset:]
        raw = sliced.encode('utf-8')
        if len(raw) > LINE_BYTES:
            budget.truncated = True
            return raw[:LINE_BYTES].decode('utf-8', errors='ignore')
        return sliced
    if len(content) <= LINE_BYTES:
        return content.decode('utf-8', errors='replace')
    budget.truncated = True
    start = 0
    if query:
        needle = query.lower().encode('utf-8')
        idx = content.lower().find(needle) if content.isascii() and query.isascii() else -1
        if idx < 0:
            text = content.decode('utf-8', errors='replace')
            cidx = text.casefold().find(query.casefold())
            if cidx > 0:
                idx = len(text[:cidx].encode('utf-8'))
        if idx > LINE_BYTES // 2:
            start = max(0, min(idx - LINE_BYTES // 3, len(content) - LINE_BYTES))
    chunk = content[start:start + LINE_BYTES]
    while start > 0 and chunk and (chunk[0] & 0xC0) == 0x80:
        chunk = chunk[1:]
    return chunk.decode('utf-8', errors='ignore')


def _grep(files, tool, query, budget, limit, *, exts=None, path_filter=None):
    ascii_re = re.compile(re.escape(query.encode('ascii')), re.IGNORECASE) if query.isascii() else None
    folded_needle = query.casefold()
    for path, _rel, fd, info in files:
        if not _matches_filters(path, exts, path_filter):
            continue
        ext = os.path.splitext(os.path.basename(path).casefold())[1].lstrip('.')
        if ext and ext in _NON_TEXT:
            continue
        try:
            data = _bytes(fd, info, budget, FILE_BYTES)
        except OSError:
            continue
        if data is None:
            budget.truncated = True
            continue
        if not data:
            continue
        # Fast C-level in-place scan before binary/UTF-8 screening for non-matching ASCII files.
        if ascii_re is not None and data.isascii():
            if not ascii_re.search(data):
                continue
            if _BINARY_CONTROL.search(data):
                continue
        else:
            if _BINARY_CONTROL.search(data):
                continue
            try:
                text = data.decode('utf-8')
            except UnicodeError:
                continue
            if folded_needle not in text.casefold():
                continue
        # A bounded snapshot, not even a path to a pinned source file, is supplied to rg.
        with os.fdopen(os.memfd_create('omascope', os.MFD_CLOEXEC), 'w+b') as snapshot:
            snapshot.write(data)
            snapshot.seek(0)
            raw = _exec([tool, '--no-config', '--fixed-strings', '--ignore-case', '--line-number',
                         '--no-filename', '--no-heading', '--color', 'never', '--encoding', 'none',
                         '--crlf', '--max-count', str(limit + 1), '-e', query, '--', '-'],
                        budget, stdin=snapshot, ok=(0, 1))
        for match in raw.split(b'\n'):
            if not match:
                continue
            number, _, content = match.partition(b':')
            if not number.isdigit():
                _fail('tool_failed', 'Invalid local search output.')
            yield {'path': path, 'line': int(number),
                   'text': _snippet(content.removesuffix(b'\r'), budget, query=query)}


def _size(value):
    return len(json.dumps(value, ensure_ascii=True))


def _collect(iterator, result, key, limit, budget):
    used = _size(result) + 1  # reserve for false (one byte longer than true)
    try:
        for row in iterator:
            budget.remaining()
            used += _size(row) + 2
            if len(result[key]) >= limit or used > RESPONSE_BYTES:
                raise _Stop
            result[key].append(row)
    except _Stop:
        budget.truncated = True
    finally:
        iterator.close()
    result['truncated'] = budget.truncated
    return result


def _read_rows(data, start, count, budget, *, offset=0):
    for line, content in enumerate(io.BytesIO(data), 1):
        if line < start:
            if line % 256 == 0:
                budget.remaining()
            continue
        if line >= start + count:
            return  # An intentional range end, not truncation.
        yield {'line': line, 'text': _snippet(content.removesuffix(b'\n').removesuffix(b'\r'), budget, offset=offset)}


def _read(policy, roots, home, args, start, count, offset=0):
    path = _absolute(args.get('path'), roots[0] if len(roots) == 1 else None, home)
    if not any(_inside(path, root) for root in roots):
        _fail('outside_scope', 'The selected file is outside active roots.')
    try:
        with policy.pin(path) as fd:
            info = os.fstat(fd)
            if not _regular(info):
                raise PermissionError
            data, _text_str, reason = _text(path, fd, info, policy.budget)
    except OSError:
        _fail('not_available', 'The selected file is not accessible or is excluded.')
    if data is None:
        _fail(reason, 'The selected file is not supported UTF-8 text within the size limit.')
    return _collect(_read_rows(data, start, count, policy.budget, offset=offset),
                    {'path': path, 'lines': [], 'truncated': False}, 'lines', count, policy.budget)


def _list_roots(policy, home):
    from . import _host

    raw_roots = _roots(policy, home)
    explicit = raw_roots is not None
    roots = [home] if raw_roots is None else raw_roots
    for root in roots:
        try:
            with policy.pin(root) as fd:
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise NotADirectoryError
                os.close(_reopen(fd))
        except OSError:
            _fail('not_available', 'An active root is not an accessible allowed directory.')
    caps = _host.load_capabilities(policy, home, _self_module())
    return {
        'roots': roots,
        'explicit': explicit,
        'systemAllowed': (not explicit) or ('/' in roots),
        'capabilities': caps,
    }


def _self_module():
    import sys
    return sys.modules[__name__]


def _list_dir(policy, roots, home, args, limit):
    raw_path = args.get('path')
    if raw_path is None:
        if len(roots) != 1:
            _fail('invalid_argument', 'Expected a path or a single active root.')
        path = roots[0]
    else:
        path = _absolute(raw_path, roots[0] if len(roots) == 1 else None, home)
    if not any(_inside(path, root) for root in roots):
        _fail('outside_scope', 'The selected directory is outside active roots.')
    budget = policy.budget
    rows = []
    try:
        with policy.pin(path) as fd:
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise NotADirectoryError
            read_fd = _reopen(fd)
            try:
                with os.scandir(read_fd) as entries:
                    for item in entries:
                        budget.visit()
                        child_path = os.path.join(path, item.name)
                        if not policy.allowed_path(child_path):
                            continue
                        try:
                            child = os.open(item.name, _PATH_FLAGS, dir_fd=read_fd)
                            try:
                                policy.check_fd(child, child_path)
                                info = os.fstat(child)
                                if stat.S_ISDIR(info.st_mode):
                                    rows.append({'name': item.name, 'path': child_path, 'type': 'dir'})
                                elif _regular(info):
                                    rows.append({'name': item.name, 'path': child_path, 'type': 'file', 'size': info.st_size})
                            finally:
                                os.close(child)
                        except OSError:
                            continue
            finally:
                os.close(read_fd)
    except _Stop:
        budget.truncated = True
    except OSError:
        _fail('not_available', 'The selected directory is not accessible or is excluded.')
    rows.sort(key=lambda row: (0 if row['type'] == 'dir' else 1, row['name'].casefold(), row['name']))
    return _collect((row for row in rows), {'path': path, 'entries': [], 'truncated': False}, 'entries', limit, budget)


def _positive(args, key, default, maximum):
    value = args.get(key, default)
    if type(value) is not int or value < 1:
        _fail('invalid_argument', f'{key} must be a positive integer.')
    return min(value, maximum)


def _non_negative(args, key, default, maximum):
    value = args.get(key, default)
    if type(value) is not int or value < 0:
        _fail('invalid_argument', f'{key} must be a non-negative integer.')
    return min(value, maximum)


_ALL_TOOLS = frozenset((
    'listRoots', 'listDir', 'readLines', 'findFiles', 'searchText',
    'gitStatus', 'gitLog', 'gitDiff',
    'readDocument',
    'systemHealth', 'userServices', 'serviceLogs', 'readClipboard',
))


def call(name: str, args: dict) -> dict:
    """Run one bounded request, returning only JSON-compatible structured data."""
    budget = _Budget()
    try:
        if not isinstance(args, dict):
            _fail('invalid_argument', 'Arguments must be an object.')
        if name not in _ALL_TOOLS:
            _fail('unknown_tool', 'Unknown local search tool.')
        policy = _Policy(budget)
        home = _absolute(os.path.expanduser('~'))
        if name == 'listRoots':
            return _list_roots(policy, home)
        if name in ('gitStatus', 'gitLog', 'gitDiff'):
            from . import _git, _host
            me = _self_module()
            caps = _host.load_capabilities(policy, home, me)
            if not caps.get('git', True):
                _fail('disabled', 'Git intelligence is disabled in OmaScope -> Tools.')
            roots = _select(policy, home, args.get('scope'))
            if name == 'gitStatus':
                return _git.git_status(policy, roots, home, args, me)
            if name == 'gitLog':
                return _git.git_log(policy, roots, home, args, me)
            return _git.git_diff(policy, roots, home, args, me)
        if name == 'readDocument':
            from . import _doc, _host
            me = _self_module()
            caps = _host.load_capabilities(policy, home, me)
            roots = _select(policy, home, args.get('scope'))
            return _doc.read_document(policy, roots, home, args, caps, me)
        if name in ('systemHealth', 'userServices', 'serviceLogs', 'readClipboard'):
            from . import _host
            me = _self_module()
            caps = _host.load_capabilities(policy, home, me)
            if name == 'systemHealth':
                return _host.system_health(policy, home, caps, me)
            if name == 'userServices':
                return _host.user_services(policy, args, caps, me)
            if name == 'serviceLogs':
                return _host.service_logs(policy, args, caps, me)
            return _host.read_clipboard(policy, args, caps, me)
        if name == 'listDir':
            limit = _positive(args, 'limit', 50, ROW_LIMIT)
            roots = _select(policy, home, args.get('scope'))
            return _list_dir(policy, roots, home, args, limit)
        if name == 'readLines':
            start = _positive(args, 'start', 1, (1 << 31) - 1)
            count = _positive(args, 'count', 50, ROW_LIMIT)
            offset = _non_negative(args, 'offset', 0, FILE_BYTES)
            roots = _select(policy, home, args.get('scope'))
            return _read(policy, roots, home, args, start, count, offset=offset)
        query = args.get('query')
        if not _safe_string(query, 512):
            _fail('invalid_argument', 'Expected a nonempty literal query of at most 512 UTF-8 bytes.')
        limit = _positive(args, 'limit', 50, ROW_LIMIT)
        exts = _parse_exts(args.get('ext'))
        path_filter = _parse_path_contains(args.get('pathContains'))
        roots = _select(policy, home, args.get('scope'))
        result = {'results': [], 'truncated': False}
        if not roots:
            return result
        tool = (shutil.which('fd') or shutil.which('fdfind')) if name == 'findFiles' else shutil.which('rg')
        if not tool:
            _fail('tool_unavailable', 'The required local search executable is not on PATH.')
        tool = os.path.abspath(tool)
        if name == 'findFiles':
            ascii_needle = query.lower() if query.isascii() else None
            file_filter = lambda path, rel: (
                _matches_filters(path, exts, path_filter)
                and _candidate_token(rel, ascii_needle) is not None
            )
        else:
            file_filter = lambda path, _rel: (
                _matches_filters(path, exts, path_filter)
                and os.path.splitext(os.path.basename(path).casefold())[1].lstrip('.') not in _NON_TEXT
            )
        with closing(_walk(policy, roots, file_filter=file_filter)) as files:
            iterator = (_find(files, tool, query, budget, exts=exts, path_filter=path_filter)
                        if name == 'findFiles' else
                        _grep(files, tool, query, budget, limit, exts=exts, path_filter=path_filter))
            return _collect(iterator, result, 'results', limit, budget)
    except _RequestError as error:
        return {'error': dict(zip(('code', 'message'), error.args))}
    except _Stop:
        if name not in ('findFiles', 'searchText'):
            return {'error': {'code': 'budget_exceeded', 'message': 'The operation budget expired.'}}
        return {'results': [], 'truncated': True}
    except OSError:
        return {'error': {'code': 'unavailable', 'message': 'Local search could not complete safely.'}}

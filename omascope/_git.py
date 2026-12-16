"""Bounded, strictly read-only Git intelligence scoped to active roots."""

import os
import shutil
import stat

_GIT_ENV = {
    'LANG': 'C.UTF-8',
    'GIT_CONFIG_NOSYSTEM': '1',
    'GIT_CONFIG_GLOBAL': '/dev/null',
    'GIT_TERMINAL_PROMPT': '0',
    'GIT_PAGER': 'cat',
    'GIT_ASKPASS': '/bin/true',
}


def _git_bin(fail):
    tool = shutil.which('git')
    if not tool:
        fail('tool_unavailable', 'git executable is not on PATH.')
    return os.path.abspath(tool)


def _git_exec(argv, budget, cwd, exec_fn, ok=(0,)):
    # Override _exec's env with safe non-interactive git defaults via -c flags + clean env.
    import selectors
    import subprocess
    from . import backend as b

    budget.remaining()
    try:
        with subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=cwd, env=_GIT_ENV,
        ) as child:
            try:
                assert child.stdout is not None
                output = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    while selector.select(budget.remaining()):
                        remaining = b.CHILD_BYTES - budget.child_bytes
                        data = os.read(child.stdout.fileno(), min(64 * 1024, remaining + 1))
                        if not data:
                            break
                        budget.child_bytes += len(data)
                        if budget.child_bytes > b.CHILD_BYTES:
                            raise b._Stop
                        output.extend(data)
                    else:
                        raise b._Stop
                if child.wait(timeout=budget.remaining()) not in ok:
                    b._fail('tool_failed', 'Read-only git query could not complete.')
                return bytes(output)
            except subprocess.TimeoutExpired:
                raise b._Stop from None
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait()
    except OSError:
        b._fail('tool_failed', 'git executable could not be started.')


def _resolve_repo(policy, roots, home, args, b):
    raw_path = args.get('path')
    if raw_path is None:
        if len(roots) != 1:
            b._fail('invalid_argument', 'Expected a repo path or a single active root.')
        path = roots[0]
    else:
        path = b._absolute(raw_path, roots[0] if len(roots) == 1 else None, home)
    if not any(b._inside(path, root) for root in roots):
        b._fail('outside_scope', 'The selected repository is outside active roots.')
    try:
        with policy.pin(path) as fd:
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise NotADirectoryError
    except OSError:
        b._fail('not_available', 'The selected directory is not accessible or is excluded.')
    git = _git_bin(b._fail)
    raw_top = _git_exec(
        [git, '--no-optional-locks', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
         'rev-parse', '--show-toplevel'],
        policy.budget, path, b._exec,
    )
    top = b._absolute(raw_top.decode('utf-8', errors='replace').strip())
    if not any(b._inside(top, root) for root in roots) or not policy.allowed_path(top):
        b._fail('outside_scope', 'Repository root is outside active roots or excluded.')
    return git, top


def _base_cmd(git):
    return [
        git, '--no-optional-locks',
        '-c', 'core.fsmonitor=false',
        '-c', 'core.hooksPath=/dev/null',
        '-c', 'core.quotepath=false',
        '-c', 'diff.external=',
    ]


def git_status(policy, roots, home, args, b):
    git, repo = _resolve_repo(policy, roots, home, args, b)
    raw = _git_exec(
        _base_cmd(git) + ['status', '--porcelain=v2', '--branch', '-z'],
        policy.budget, repo, b._exec,
    )
    branch = ''
    head = ''
    upstream = None
    ahead = 0
    behind = 0
    staged = []
    modified = []
    untracked = []
    cap = 100
    truncated = False

    tokens = raw.split(b'\0')
    i = 0
    while i < len(tokens):
        entry = tokens[i].decode('utf-8', errors='replace')
        i += 1
        if not entry:
            continue
        if entry.startswith('# branch.head '):
            branch = entry[14:]
        elif entry.startswith('# branch.oid '):
            oid = entry[13:]
            head = '' if oid == '(initial)' else oid[:12]
        elif entry.startswith('# branch.upstream '):
            upstream = entry[18:]
        elif entry.startswith('# branch.ab '):
            parts = entry[12:].split()
            if len(parts) == 2:
                ahead = abs(int(parts[0]))
                behind = abs(int(parts[1]))
        elif entry.startswith('? '):
            rel = entry[2:]
            full = repo + '/' + rel
            if policy.allowed_path(full):
                if len(untracked) < cap:
                    untracked.append(rel)
                else:
                    truncated = True
        elif entry.startswith(('1 ', '2 ', 'u ')):
            fields = entry.split(' ')
            xy = fields[1] if len(fields) > 1 else '..'
            if entry.startswith('2 '):
                rel = entry.split('\t', 1)[0].split(' ', 9)[-1]
                i += 1  # Skip original path token for rename/copy.
            elif entry.startswith('u '):
                rel = entry.split(' ', 10)[-1]
            else:
                rel = entry.split(' ', 8)[-1]
            full = repo + '/' + rel
            if not policy.allowed_path(full):
                continue
            if xy[0] != '.':
                if len(staged) < cap:
                    staged.append({'status': xy[0], 'path': rel})
                else:
                    truncated = True
            if xy[1] != '.':
                if len(modified) < cap:
                    modified.append({'status': xy[1], 'path': rel})
                else:
                    truncated = True

    return {
        'repo': repo,
        'branch': branch,
        'head': head,
        'upstream': upstream,
        'ahead': ahead,
        'behind': behind,
        'dirty': bool(staged or modified or untracked),
        'staged': staged,
        'modified': modified,
        'untracked': untracked,
        'truncated': truncated,
    }


def git_log(policy, roots, home, args, b):
    limit = b._positive(args, 'limit', 10, 50)
    git, repo = _resolve_repo(policy, roots, home, args, b)
    raw = _git_exec(
        _base_cmd(git) + ['log', '-n', str(limit + 1), '--format=%H%x1f%h%x1f%cI%x1f%an%x1f%s%x1e'],
        policy.budget, repo, b._exec, ok=(0, 128),
    )
    commits = []
    truncated = False
    for record in raw.decode('utf-8', errors='replace').split('\x1e'):
        record = record.strip('\n')
        if not record:
            continue
        parts = record.split('\x1f')
        if len(parts) < 5:
            continue
        if len(commits) >= limit:
            truncated = True
            break
        commits.append({
            'hash': parts[0],
            'short': parts[1],
            'date': parts[2],
            'author': parts[3][:80],
            'subject': parts[4][:200],
        })
    return {'repo': repo, 'commits': commits, 'truncated': truncated}


def git_diff(policy, roots, home, args, b):
    staged = bool(args.get('staged', False))
    limit = b._positive(args, 'limit', 200, 400)
    git, repo = _resolve_repo(policy, roots, home, args, b)
    rel_file = args.get('file')
    pathspec = []
    if rel_file is not None:
        if not b._safe_string(rel_file, 1024) or '..' in rel_file.split('/') or rel_file.startswith('/'):
            b._fail('invalid_argument', 'file must be a safe repo-relative path.')
        full = b._absolute(repo + '/' + rel_file)
        if not b._inside(full, repo) or not policy.allowed_path(full):
            b._fail('not_available', 'The selected file is excluded or outside the repository.')
        pathspec = ['--', rel_file]

    base = _base_cmd(git) + ['diff', '--no-ext-diff', '--no-textconv', '--color=never']
    if staged:
        base.append('--cached')

    stat_raw = _git_exec(base + ['--stat'] + pathspec, policy.budget, repo, b._exec)
    diff_raw = _git_exec(base + ['--unified=3'] + pathspec, policy.budget, repo, b._exec)

    # Filter out any hunks belonging to private/excluded files.
    out_lines = []
    skip_section = False
    truncated = False
    used = 0
    budget_bytes = 48 * 1024
    for raw_line in diff_raw.decode('utf-8', errors='replace').splitlines():
        if raw_line.startswith('diff --git '):
            parts = raw_line.split(' ')
            b_path = parts[-1][2:] if len(parts) >= 4 and parts[-1].startswith('b/') else ''
            skip_section = bool(b_path) and not policy.allowed_path(repo + '/' + b_path)
        if skip_section:
            continue
        if len(out_lines) >= limit or used + len(raw_line) > budget_bytes:
            truncated = True
            break
        clipped = raw_line[:b.LINE_BYTES]
        if len(raw_line) > b.LINE_BYTES:
            truncated = True
        out_lines.append(clipped)
        used += len(clipped) + 1

    stat_lines = [
        line for line in stat_raw.decode('utf-8', errors='replace').splitlines()
        if not any(part and not policy.allowed_path(repo + '/' + part)
                   for part in [line.split('|', 1)[0].strip()] if '|' in line)
    ]
    return {
        'repo': repo,
        'staged': staged,
        'stat': '\n'.join(stat_lines[:60]),
        'lines': out_lines,
        'truncated': truncated,
    }

import builtins
import io
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from omascope import backend as b


class BackendTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='local-search-fixture-')
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.home = self.base / 'home'
        self.home.mkdir()
        self.xdg = self.base / 'xdg'
        self.env = patch.dict(os.environ, {'HOME': str(self.home), 'XDG_CONFIG_HOME': str(self.xdg)})
        self.env.start()
        self.addCleanup(self.env.stop)
        # CI scratch may itself be in .hermes. Exempt exactly the fixture prefix; all
        # descendants still run through the real deny rules, mount checks and opens.
        original = b._private_path
        fixture_prefix = str(self.base)
        blocker = patch.object(b, '_private_path', new=lambda path: original(
            path[len(fixture_prefix):] if b._inside(path, fixture_prefix) else path))
        blocker.start()
        self.addCleanup(blocker.stop)

    def put(self, path, data=b'Needle\n', *, under=None):
        target = (self.home if under is None else under) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def config(self, roots, under=None):
        return self.put('omascope/config.json',
                        json.dumps({'roots': [str(root) for root in roots]}).encode(),
                        under=self.xdg if under is None else under)

    def find(self, query, **args):
        if not (shutil.which('fd') or shutil.which('fdfind')):
            self.skipTest('fd or fdfind not available')
        return b.call('findFiles', dict(args, query=query))

    def grep(self, query, **args):
        if not shutil.which('rg'):
            self.skipTest('rg not available')
        return b.call('searchText', dict(args, query=query))

    def read(self, path, **args):
        return b.call('readLines', dict(args, path=str(path)))

    def error(self, result, code):
        self.assertEqual(result.get('error', {}).get('code'), code, result)

    def test_fd_real_literal_hidden_duplicates_and_narrow_scope(self):
        one = self.put('.config/omarchy/-[needle].txt')
        two = self.put('notes/-[needle].txt')
        self.put('notes/-n.txt')
        self.put('.gitignore', b'notes/\n')
        self.put('.fdignore', b'*\n', under=self.base)
        result = self.find('-[NEEDLE]')
        self.assertEqual({str(one), str(two)}, {row['path'] for row in result['results']})
        self.assertFalse(result['truncated'])
        self.assertEqual(self.find('-[needle]', scope='~/notes'),
                         {'results': [{'path': str(two)}], 'truncated': False})
        long_s = self.put('notes/ſrc.txt')
        self.assertEqual(self.find('src'), {'results': [{'path': str(long_s)}], 'truncated': False})

    def test_rg_real_literal_crlf_unicode_and_read_range(self):
        file = self.put('notes/note.txt', 'first\r\n-Néedle[0]\r\nlast'.encode())
        self.put('notes/decoy.txt', b'Needle0\n')
        with patch.dict(os.environ, {'RIPGREP_CONFIG_PATH': str(self.put('rg-args', b'--invert-match\n'))}):
            self.assertEqual(self.grep('-néedle[0]'), {'results': [
                {'path': str(file), 'line': 2, 'text': '-Néedle[0]'}], 'truncated': False})
        self.assertEqual(self.read('notes/note.txt', start=2, count=2), {'path': str(file), 'lines': [
            {'line': 2, 'text': '-Néedle[0]'}, {'line': 3, 'text': 'last'}], 'truncated': False})
        self.assertEqual(self.read(file, start=50)['lines'], [])
        self.assertEqual(self.read(self.put('empty', b''))['lines'], [])
        self.assertEqual(self.read(self.put('blank', b'\n'))['lines'], [{'line': 1, 'text': ''}])

    def test_roots_xdg_home_fallback_and_system_read_without_system_scan(self):
        left = self.put('project-a/file')
        outside = self.put('project-b/file')
        right = self.put('folder/file', under=self.base)
        self.error(self.read(right), 'outside_scope')
        self.assertEqual(self.read(right, scope='system')['lines'][0]['text'], 'Needle')
        self.config([left.parent, str(left.parent) + '/', right.parent])
        matches = self.grep('needle', scope='home')
        expected = {str(left), str(right)}
        self.assertEqual({row['path'] for row in matches['results']}, expected)
        self.error(self.read('file'), 'invalid_argument')
        self.error(self.read(outside), 'outside_scope')
        self.error(self.read(outside, scope='system'), 'outside_scope')
        self.assertEqual({row['path'] for row in self.find('file', scope='system')['results']}, expected)
        self.assertEqual({row['path'] for row in self.grep('needle', scope='system')['results']}, expected)
        self.assertEqual(self.read(right, scope='system')['lines'][0]['text'], 'Needle')
        self.error(self.grep('needle', scope=str(self.home)), 'outside_scope')
        self.config([])
        self.assertEqual(self.find('file'), {'results': [], 'truncated': False})
        self.assertEqual(self.find('file', scope='system'), {'results': [], 'truncated': False})
        self.assertEqual(self.grep('needle', scope='system'), {'results': [], 'truncated': False})
        self.error(self.read(left, scope='system'), 'outside_scope')
        (self.xdg / 'omascope/config.json').write_text('{bad json')
        self.error(self.grep('needle'), 'invalid_config')
        self.error(self.grep('needle', scope='system'), 'invalid_config')
        self.config(['relative'])
        self.error(self.grep('needle'), 'invalid_config')
        with patch.dict(os.environ, {'XDG_CONFIG_HOME': ''}):
            self.config([right.parent], under=self.home / '.config')
            self.assertEqual(self.read('file')['path'], str(right))
        self.config(['/'])  # Intentionally system-wide; don't enumerate the real system.
        self.assertEqual(self.read(outside, scope='system')['lines'][0]['text'], 'Needle')
        self.error(self.read('/proc/self/status', scope='system'), 'not_available')

    def test_known_application_auth_files_never_enter_search_or_read(self):
        blocked_auth = ('.local/share/opencode/auth.json', '.config/rclone/rclone.conf',
                        '.config/composer/auth.json', '.pypirc', '.boto')
        for blocked in blocked_auth:
            self.put(blocked, b'SyntheticAuthMarker\n')
            self.error(self.read(self.home / blocked, scope='system'), 'not_available')
        allowed = self.put('notes/reference.txt', b'Ordinary reference\n')
        self.config([self.home])  # Explicit system requests must search only this fixture.
        for scope in ({}, {'scope': 'system'}):
            with self.subTest(scope=scope):
                for query in ('auth.json', 'rclone.conf', '.pypirc', '.boto'):
                    self.assertEqual(self.find(query, **scope), {'results': [], 'truncated': False})
                self.assertEqual(self.grep('SyntheticAuthMarker', **scope),
                                 {'results': [], 'truncated': False})
                self.assertEqual(self.grep('ordinary', **scope)['results'][0]['path'], str(allowed))
                for blocked in blocked_auth:
                    self.error(self.read(self.home / blocked, **scope), 'not_available')

    def test_no_links_specials_or_sensitive_bytes_reach_tools(self):
        file = self.put('safe-needle.txt', b'OK Needle\n')
        known_private = [
            '.HeRmEs/profiles/alice/needle.txt', 'Team Vault/needle.txt',
            'ledger.sqlite3-wal', 'journal.db.old', 'books.duckdb', '.ssh/needle.txt',
            '.config/google-chrome/Default/needle.txt', '.gnupg/needle.txt', 'script.env',
            'Financial Data/2026/needle.txt', 'Brokerage-Notes/needle.txt', 'Team-Private/needle.txt',
            '.cache/needle.txt', 'id_ed25519.pub', 'secret.pem',
            '.local/share/opencode/auth.json', '.config/rclone/rclone.conf',
        ]
        for name in known_private:
            self.put(name, b'PRIVATE Needle\n')
        # A larger denied tree must be pruned, not walked and post-filtered.
        for n in range(350):
            self.put(f'.hermes/history/{n:04}-needle.txt', b'PRIVATE Needle\n')
        os.symlink(self.home / '.HeRmEs', self.home / 'alias-needle')
        os.symlink(self.home / known_private[0], self.home / 'link-needle.txt')
        os.link(self.home / known_private[0], self.home / 'hard-needle.txt')
        os.mkfifo(self.home / 'fifo-needle.txt')
        peer = socket.socket(socket.AF_UNIX)
        self.addCleanup(peer.close)
        # AF_UNIX has a short path limit, so bind this fixture name relative to its directory.
        cwd = os.getcwd()
        try:
            os.chdir(self.home)
            peer.bind('sock-needle.txt')
        finally:
            os.chdir(cwd)
        rg_inputs, fd_inputs = [], []
        real_exec = b._exec

        def spy(argv, budget, **kwargs):
            if Path(argv[0]).name == 'rg':
                stdin = kwargs['stdin']
                rg_inputs.append(stdin.read())
                stdin.seek(0)
                self.assertEqual(argv[-1], '-')
                self.assertNotIn(str(file), argv)
            else:
                fd_inputs.append(sorted(p.name for p in Path(kwargs['cwd']).iterdir()))
            return real_exec(argv, budget, **kwargs)

        with patch.object(b, '_exec', side_effect=spy):
            self.assertEqual(self.grep('needle'), {'results': [
                {'path': str(file), 'line': 1, 'text': 'OK Needle'}], 'truncated': False})
            self.assertEqual(self.find('needle')['results'], [{'path': str(file)}])
        self.assertEqual(rg_inputs, [b'OK Needle\n'])
        self.assertEqual(fd_inputs, [[file.name]])
        for name in known_private + ['alias-needle/profiles/alice/needle.txt',
                                     'link-needle.txt', 'hard-needle.txt',
                                     'fifo-needle.txt', 'sock-needle.txt']:
            with self.subTest(name=name):
                self.error(self.read(self.home / name, scope='system'), 'not_available')
        self.error(self.grep('needle', scope=str(self.home / '.HeRmEs')), 'not_available')
        self.config([self.home / 'alias-needle'])
        self.error(self.grep('needle'), 'not_available')

    def test_mount_policy_prunes_remote_virtual_and_subtree_binds_before_open(self):
        allowed = self.put('plain/file.txt')
        denied = [self.put(f'{name}/denied.txt') for name in ('remote', 'virtual', 'mapped', 'unknown')]
        original_open = builtins.open
        original_osopen = os.open
        # The main mount and its descriptor IDs are real. Append synthetic covering mounts
        # so the test needs neither mount privileges nor a live network/host filesystem scan.
        with original_open('/proc/self/mountinfo', 'rb') as file:
            info = file.read()
        for i, (file, fs, base) in enumerate(zip(denied, ('nfs', 'proc', 'ext4', 'newfs'),
                                                ('/', '/', '/home/alice/.ssh', '/')), 100_000):
            point = str(file.parent).replace(' ', r'\040').encode()
            info += f'{i} 1 0:0 {base} '.encode() + point + f' rw - {fs} device rw\n'.encode()

        def mount_open(file, *args, **kw):
            return io.BytesIO(info) if file == '/proc/self/mountinfo' else original_open(file, *args, **kw)

        def checked_osopen(path, *args, **kw):
            self.assertNotIn(path, {'remote', 'virtual', 'mapped', 'unknown'})
            return original_osopen(path, *args, **kw)

        with patch('builtins.open', side_effect=mount_open), patch.object(os, 'open', side_effect=checked_osopen):
            self.assertEqual(self.grep('needle')['results'], [{'path': str(allowed), 'line': 1, 'text': 'Needle'}])
            for file in denied:
                self.error(self.read(file), 'not_available')
        self.assertTrue(b._private_path('/home/alice/.hermes/profiles/alice/.env'))

    def test_arguments_and_config_symlink(self):
        self.put('notes/file')
        for value in ('notes/../notes/file', '../escape', 'notes/\x00file', 'notes/line\nfeed', '\udcff'):
            self.error(self.read(value), 'invalid_argument')
        self.error(self.read('notes/file', start=True), 'invalid_argument')
        self.error(self.read('notes/file', count=0), 'invalid_argument')
        self.error(self.find('x' * 513), 'invalid_argument')
        self.error(self.grep('line\nfeed'), 'invalid_argument')
        cfg = self.config([self.home / 'notes'])
        cfg.unlink()
        cfg.symlink_to(self.base / 'nonexistent')
        self.error(self.read('notes/file'), 'invalid_config')
        self.error(self.read(self.home / 'notes/file', scope='system'), 'invalid_config')
        cfg.unlink()
        self.config([self.home / 'notes'])
        with patch.object(b, '_reopen', side_effect=FileNotFoundError):
            self.error(self.read(self.home / 'notes/file', scope='system'), 'invalid_config')
        cfg.unlink()
        self.assertEqual(self.read(self.home / 'notes/file', scope='system')['lines'][0]['text'], 'Needle')

    def test_large_files_line_result_and_output_caps(self):
        long = self.put('long.txt', b'Needle ' + b'a' * (b.LINE_BYTES * 4) + b'\n')
        oversized = self.put('oversized.txt', b'Needle ' + b'z' * b.FILE_BYTES)
        just_at_cap = self.put('at-cap.txt', b'x' * b.FILE_BYTES)
        self.error(self.read(oversized), 'file_too_large')
        self.assertTrue(self.read(just_at_cap)['truncated'])
        self.assertEqual(len(self.read(long)['lines'][0]['text']), b.LINE_BYTES)
        matches = self.grep('Needle')
        self.assertTrue(matches['truncated'])
        self.assertEqual([row['path'] for row in matches['results']], [str(long)])
        self.assertTrue(matches['results'][0]['text'].startswith('Needle'))
        self.assertLessEqual(len(matches['results'][0]['text'].encode()), b.LINE_BYTES)
        self.put('page.txt', b'Needle ' + b'q\nNeedle ' * 250)
        self.assertEqual(len(self.read('page.txt', count=1000)['lines']), b.ROW_LIMIT)
        self.assertEqual(len(self.grep('Needle', limit=3)['results']), 3)
        self.assertTrue(self.grep('Needle', limit=3)['truncated'])
        for i in range(20):
            self.put(f'plain/{i:02}.txt', ('Needle ' + '😀' * 480).encode())
        response = self.grep('Needle', scope='~/plain')
        self.assertLessEqual(len(json.dumps(response, ensure_ascii=True)), b.RESPONSE_BYTES)
        self.assertTrue(response['results'])
        self.assertTrue(response['truncated'])

    def test_formats_total_input_entry_and_depth_limits(self):
        for path, data in (('scan.pdf', b'%PDF-1.7 fake Needle'), ('office.docx', b'Needle'),
                           ('image.png', b'Needle'), ('binary', b'\0Needle'),
                           ('wrong-encoding', b'\xffNeedle')):
            self.put(path, data)
            self.error(self.read(path), 'unsupported_format')
        self.assertEqual(self.grep('needle')['results'], [])
        self.assertEqual(len(self.find('scan.pdf')['results']), 1)
        for i in range(10):
            self.put(f'input/{i:02}-needle.txt', b'Needle ' + b'w' * 600)
        with patch.object(b, 'TOTAL_BYTES', 1024):
            partial = self.grep('needle', scope='~/input')
        self.assertEqual(len(partial['results']), 1)
        self.assertTrue(partial['truncated'])
        with patch.object(b, 'BATCH_SIZE', 2), patch.object(b, 'ENTRY_LIMIT', 3):
            partial = self.find('needle', scope='~/input')
            self.assertEqual(self.find('not-present', scope='~/input'), {'results': [], 'truncated': True})
        self.assertEqual(len(partial['results']), 3)
        self.assertTrue(partial['truncated'])
        self.put('deep/x/y/z/needle.txt')
        with patch.object(b, 'DEPTH_LIMIT', 2):
            self.assertEqual(self.find('needle', scope='~/deep'), {'results': [], 'truncated': True})

    def test_find_large_tree_with_real_fd_batches_and_limit(self):
        for i in range(700):
            self.put(f'large/{i:04}-needle.txt')
        response = self.find('needle', scope='~/large', limit=999)
        self.assertEqual(len(response['results']), b.ROW_LIMIT)
        self.assertEqual(len({row['path'] for row in response['results']}), b.ROW_LIMIT)
        self.assertTrue(response['truncated'])
        self.assertEqual(self.find('0699-needle', scope='~/large'), {'results': [
            {'path': str(self.home / 'large/0699-needle.txt')}], 'truncated': False})

    def test_find_sparse_match_on_large_nested_project(self):
        for folder in range(128):
            parent = self.home / 'project' / f'module-{folder:03d}' / 'src'
            parent.mkdir(parents=True)
            for file in range(64):
                (parent / f'component-{file:03d}.py').touch()
        hit = self.put('project/module-127/src/needlematch-publish.py')
        self.put('project/.hermes/needlematch-denied.py')
        real_exec = b._exec
        projected = []

        def track(argv, budget, **kwargs):
            projected.append(sorted(p.name for p in Path(kwargs['cwd']).iterdir()))
            return real_exec(argv, budget, **kwargs)

        with patch.object(b, '_exec', new=track):
            self.assertEqual(self.find('NeedleMatch', scope='~/project'), {'results': [
                {'path': str(hit)}], 'truncated': False})
            self.assertEqual(self.find('AbsentMarker', scope='~/project'), {'results': [], 'truncated': False})
        self.assertEqual(projected, [[hit.name]])

    def test_child_deadline_output_cap_and_missing_tool(self):
        now = time.monotonic()
        with self.assertRaises(b._Stop):
            b._exec([sys.executable, '-c', 'import time; time.sleep(10)'], b._Budget(deadline=now + 0.15))
        self.assertLess(time.monotonic() - now, 2)
        with patch.object(b, 'CHILD_BYTES', 256):
            with self.assertRaises(b._Stop):
                b._exec([sys.executable, '-c', 'import os; os.write(1, b"x"*300)'], b._Budget())
        with patch.object(b.shutil, 'which', return_value=None):
            self.error(b.call('findFiles', {'query': 'x'}), 'tool_unavailable')
            self.error(b.call('searchText', {'query': 'x'}), 'tool_unavailable')

    def test_list_roots_and_list_dir_enforce_scope_and_privacy(self):
        repo_a = self.home / 'repo-a'
        repo_b = self.home / 'repo-b'
        self.put('repo-a/src/app.py', b'print(1)\n')
        self.put('repo-a/README.md', b'# hi\n')
        self.put('repo-a/.gemini/secret.txt', b'token\n')
        self.put('repo-b/other.txt', b'other\n')
        os.symlink(repo_b / 'other.txt', repo_a / 'link.txt')

        default_roots = b.call('listRoots', {})
        self.assertEqual(default_roots['roots'], [str(self.home)])
        self.assertFalse(default_roots['explicit'])
        self.assertTrue(default_roots['systemAllowed'])
        self.assertFalse(default_roots['capabilities']['health'])
        self.assertFalse(default_roots['capabilities']['clipboard'])

        self.config([repo_a])
        explicit_roots = b.call('listRoots', {})
        self.assertEqual(explicit_roots['roots'], [str(repo_a)])
        self.assertTrue(explicit_roots['explicit'])
        self.assertFalse(explicit_roots['systemAllowed'])

        listing = b.call('listDir', {})
        self.assertEqual(listing['path'], str(repo_a))
        self.assertFalse(listing['truncated'])
        self.assertEqual([(row['name'], row['type']) for row in listing['entries']],
                         [('src', 'dir'), ('README.md', 'file')])
        self.error(b.call('listDir', {'path': str(repo_b)}), 'outside_scope')
        self.error(b.call('listDir', {'path': str(repo_a / '.gemini')}), 'not_available')
        self.error(self.read(repo_a / '.gemini/secret.txt'), 'not_available')

        self.config([repo_a, repo_b])
        self.error(b.call('listDir', {}), 'invalid_argument')
        self.assertEqual(b.call('listDir', {'path': str(repo_b)})['entries'][0]['name'], 'other.txt')

        self.config([])
        empty_roots = b.call('listRoots', {})
        self.assertEqual(empty_roots['roots'], [])
        self.assertTrue(empty_roots['explicit'])
        self.assertFalse(empty_roots['systemAllowed'])
        self.error(b.call('listDir', {'path': str(repo_a)}), 'outside_scope')

    def test_ext_path_filters_dotless_text_and_grep_ascii_prefilter(self):
        hit_py = self.put('proj/src/match.py', b'TargetMarker = 1\n')
        self.put('proj/docs/match.md', b'TargetMarker in docs\n')
        self.put('proj/tests/match.py', b'TargetMarker in tests\n')
        dotless = self.put('proj/src/bin', b'plain text inside dotless bin\n')
        for i in range(40):
            self.put(f'proj/src/noise-{i:02d}.py', f'unrelated content {i}\n'.encode())

        self.assertEqual(self.read(dotless)['lines'][0]['text'], 'plain text inside dotless bin')
        self.assertEqual(self.find('match', scope='~/proj', ext='.py', pathContains='src/'),
                         {'results': [{'path': str(hit_py)}], 'truncated': False})
        self.error(self.find('match', ext='py/bad'), 'invalid_argument')

        rg_calls = 0
        real_exec = b._exec

        def count_rg(argv, budget, **kwargs):
            nonlocal rg_calls
            if Path(argv[0]).name == 'rg':
                rg_calls += 1
            return real_exec(argv, budget, **kwargs)

        with patch.object(b, '_exec', side_effect=count_rg):
            res = self.grep('targetmarker', scope='~/proj', ext='py', pathContains='/src/')
        self.assertEqual(res, {'results': [{'path': str(hit_py), 'line': 1, 'text': 'TargetMarker = 1'}],
                               'truncated': False})
        self.assertEqual(rg_calls, 1)

    def test_find_path_segments_visible_first_and_centered_long_line_snippets(self):
        # Matching a parent directory name in findFiles
        nested = self.put('thinkorswim-workspaces/workspace.xml', b'<chart>ok</chart>\n')
        self.assertEqual(self.find('thinkorswim', scope='~/thinkorswim-workspaces'),
                         {'results': [], 'truncated': False})
        self.assertEqual(self.find('thinkorswim')['results'], [{'path': str(nested)}])

        # Visible folders are visited before deep hidden trees under tight entry budgets
        for i in range(40):
            self.put(f'.hidden-noise/sub/{i:02d}.txt', b'noise\n')
        visible = self.put('docs/visible-needle.txt', b'VisibleNeedle\n')
        with patch.object(b, 'ENTRY_LIMIT', 25):
            found = self.find('visible-needle')
        self.assertEqual(found['results'], [{'path': str(visible)}])

        # Long minified line: searchText centers the 2 KiB window on the match; readLines supports offset
        prefix = 'A' * 6000
        suffix = 'Z' * 6000
        minified = self.put('docs/minified.xml', (prefix + 'DEEP_NEEDLE_TOKEN' + suffix + '\n').encode())
        hit = self.grep('deep_needle_token', scope='~/docs')
        self.assertTrue(hit['truncated'])
        self.assertIn('DEEP_NEEDLE_TOKEN', hit['results'][0]['text'])
        self.assertLessEqual(len(hit['results'][0]['text'].encode('utf-8')), b.LINE_BYTES)

        chunk = self.read(minified, start=1, count=1, offset=5995)
        self.assertTrue(chunk['lines'][0]['text'].startswith('AAAAADEEP_NEEDLE_TOKEN'))
        self.error(self.read(minified, offset=-1), 'invalid_argument')

    def test_git_intelligence_read_only_and_scoped(self):
        if not shutil.which('git'):
            self.skipTest('git not available')
        import subprocess
        repo = self.home / 'myrepo'
        repo.mkdir()
        env = {'PATH': os.environ['PATH'], 'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 't@example.com',
               'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 't@example.com'}
        subprocess.run(['git', 'init', '-q'], cwd=repo, env=env, check=True)
        self.put('myrepo/app.py', b'x = 1\n')
        subprocess.run(['git', 'add', 'app.py'], cwd=repo, env=env, check=True)
        subprocess.run(['git', 'commit', '-q', '-m', 'Initial commit'], cwd=repo, env=env, check=True)
        self.put('myrepo/app.py', b'x = 2\n')
        self.put('myrepo/secret.env', b'TOKEN=abc\n')
        self.put('myrepo/notes.txt', b'hello\n')

        self.config([repo])
        st = b.call('gitStatus', {})
        self.assertEqual(st['repo'], str(repo))
        self.assertTrue(st['dirty'])
        self.assertEqual([m['path'] for m in st['modified']], ['app.py'])
        self.assertEqual(st['untracked'], ['notes.txt'])
        self.assertNotIn('secret.env', st['untracked'])

        log = b.call('gitLog', {'limit': 5})
        self.assertEqual(len(log['commits']), 1)
        self.assertEqual(log['commits'][0]['subject'], 'Initial commit')

        diff = b.call('gitDiff', {})
        self.assertIn('+x = 2', '\n'.join(diff['lines']))
        self.error(b.call('gitDiff', {'file': 'secret.env'}), 'not_available')

        self.put('omascope/capabilities.json', json.dumps({'git': False}).encode(), under=self.xdg)
        self.error(b.call('gitStatus', {}), 'disabled')

    def test_read_document_docx_and_opt_in_host_capabilities(self):
        import zipfile
        docx_path = self.home / 'spec.docx'
        with zipfile.ZipFile(docx_path, 'w') as zf:
            zf.writestr(
                'word/document.xml',
                '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>Hello Docx World</w:t></w:r></w:p></w:body></w:document>',
            )
        doc = b.call('readDocument', {'path': str(docx_path)})
        self.assertEqual(doc['format'], 'docx')
        self.assertFalse(doc['ocrUsed'])
        self.assertEqual(doc['lines'][0]['text'], 'Hello Docx World')

        # Opt-in host capabilities fail closed by default.
        self.error(b.call('systemHealth', {}), 'disabled')
        self.error(b.call('userServices', {}), 'disabled')
        self.error(b.call('serviceLogs', {'unit': 'foo.service'}), 'disabled')
        self.error(b.call('readClipboard', {}), 'disabled')

        # Enable health opt-in and verify systemHealth works without shell access.
        self.put('omascope/capabilities.json', json.dumps({'health': True}).encode(), under=self.xdg)
        health = b.call('systemHealth', {})
        self.assertIn('memory', health)
        self.assertIn('diskHome', health)
        self.error(b.call('serviceLogs', {'unit': '--bad-flag'}), 'invalid_argument')
        self.error(b.call('readClipboard', {}), 'disabled')

    def test_pdf_ocr_bounds_dimensions_memory_and_temp_storage(self):
        import resource
        from omascope import _doc

        # Direct _exec enforcement: RLIMIT_FSIZE=0 blocks temporary file writes and max_bytes caps stdout.
        tmp_probe = self.base / 'blocked-write.bin'
        with self.assertRaises(b._RequestError):
            b._exec(
                [sys.executable, '-c',
                 f'import os; fd = os.open({str(tmp_probe)!r}, os.O_CREAT | os.O_WRONLY, 0o600); os.write(fd, b"x" * 16)'],
                b._Budget(),
                rlimits={resource.RLIMIT_FSIZE: 0},
            )
        self.assertEqual(tmp_probe.stat().st_size if tmp_probe.exists() else 0, 0)
        with self.assertRaises(b._Stop):
            b._exec(
                [sys.executable, '-c', 'import os; os.write(1, b"x" * 2048)'],
                b._Budget(),
                max_bytes=512,
            )

        if not (shutil.which('pdftoppm') and shutil.which('tesseract')):
            self.skipTest('pdftoppm or tesseract not available')

        # Build a 2-page PDF where page 2 has an oversized 50000x50000 pt MediaBox.
        objs = [
            b'1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n',
            b'2 0 obj << /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >> endobj\n',
            b'3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 5 0 R '
            b'/Resources << /Font << /F1 6 0 R >> >> >> endobj\n',
            b'4 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 50000 50000] /Contents 5 0 R '
            b'/Resources << /Font << /F1 6 0 R >> >> >> endobj\n',
        ]
        stream = b'BT /F1 24 Tf 72 700 Td (Hello OmaScope OCR) Tj ET'
        objs.append(f'5 0 obj << /Length {len(stream)} >> stream\n'.encode() + stream + b'\nendstream endobj\n')
        objs.append(b'6 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n')
        raw_pdf = bytearray(b'%PDF-1.4\n')
        offsets = [0]
        for obj in objs:
            offsets.append(len(raw_pdf))
            raw_pdf.extend(obj)
        xref = len(raw_pdf)
        raw_pdf.extend(f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode())
        for off in offsets[1:]:
            raw_pdf.extend(f'{off:010d} 00000 n \n'.encode())
        raw_pdf.extend(f'trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
        pdf_path = self.put('scan.pdf', bytes(raw_pdf))

        seen_calls = []
        real_exec = b._exec

        def spy_exec(argv, budget, **kwargs):
            seen_calls.append((Path(argv[0]).name, argv, kwargs.get('rlimits'), kwargs.get('max_bytes')))
            return real_exec(argv, budget, **kwargs)

        with patch.object(b, '_exec', side_effect=spy_exec):
            res = b.call('readDocument', {'path': str(pdf_path), 'ocr': True, 'pages': '1-2'})
        self.assertEqual(res['format'], 'pdf')
        self.assertTrue(res['ocrUsed'])
        self.assertFalse(res['truncated'])
        joined = '\n'.join(row['text'] for row in res['lines'])
        self.assertIn('Hello OmaScope OCR', joined)

        ppm_calls = [item for item in seen_calls if item[0] == 'pdftoppm']
        self.assertEqual(len(ppm_calls), 2)
        for _name, argv, rlimits, max_bytes in ppm_calls:
            self.assertIn('-scale-to', argv)
            self.assertIn(str(_doc.OCR_MAX_DIM), argv)
            self.assertIn('-singlefile', argv)
            self.assertEqual(argv[-1], '-')
            self.assertEqual(rlimits[resource.RLIMIT_FSIZE], 0)
            self.assertEqual(rlimits[resource.RLIMIT_AS], _doc.SUBPROCESS_AS_BYTES)
            self.assertLessEqual(max_bytes, _doc.OCR_PAGE_PNG_BYTES)

        # Exceeding the per-page PNG byte budget fails cleanly without writing temp files.
        with patch.object(_doc, 'OCR_PAGE_PNG_BYTES', 512):
            self.error(b.call('readDocument', {'path': str(pdf_path), 'ocr': True, 'pages': '1'}), 'budget_exceeded')


if __name__ == '__main__':
    unittest.main()

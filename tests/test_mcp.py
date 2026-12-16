"""Isolated stdio fixtures; never import or exercise live backend data."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_BACKEND = """
import json
from pathlib import Path
import time


def call(name, args):
    with Path('calls.jsonl').open('a', encoding='utf-8') as out:
        print(json.dumps([name, args]), file=out)
    print('fixture backend diagnostic (not MCP output)')
    if args.get('query') == 'fixture-stall':
        time.sleep(25)
    if args.get('query') == 'fixture-overflow':
        return {'results': ['x' * 270000]}
    path = '/fixture/demo.txt'
    if name == 'listRoots':
        return {'roots': ['/fixture'], 'explicit': True, 'systemAllowed': False}
    if name == 'listDir':
        return {'path': '/fixture', 'entries': [{'name': 'demo.txt', 'path': path, 'type': 'file', 'size': 14}], 'truncated': False}
    if name == 'findFiles':
        return {'results': [{'path': path}], 'truncated': False}
    if name == 'searchText':
        return {'results': [{'path': path, 'line': 2, 'text': 'fixture needle'}], 'truncated': False}
    if args['path'] != path:
        return {'error': {'code': 'outside_scope', 'message': 'Outside fixture root'}}
    return {'path': path, 'lines': [{'line': 2, 'text': 'fixture needle'}], 'truncated': False}
"""


def request(number, method, params=None):
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params or {}}


def tool(number, name, **args):
    return request(number, "tools/call", {"name": name, "arguments": args})


HELLO = [
    request(1, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                               "clientInfo": {"name": "fixture", "version": "1"}}),
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
]
CHAIN = """
const roots = listRoots().roots;
const listed = listDir({path: roots[0], limit: 5}).entries[0];
const file = findFiles({query: 'demo', scope: 'home', limit: 1, ext: 'txt'}).results[0];
const hit = searchText({query: 'needle', limit: 1, pathContains: listed.name}).results.find(row => row.path === file.path);
return readLines({path: hit.path, start: hit.line, count: 1}).lines.map(row => row.text.toUpperCase());
"""


@contextmanager
def fixture():
    with tempfile.TemporaryDirectory(prefix="omascope-mcp-") as tmp:
        work = Path(tmp)
        package = work / "omascope"
        # Do not even copy the integrated backend; there is no production fallback.
        for name in ("__init__", "__main__", "_api", "_audit", "_broker", "_sandbox", "_wire", "_worker"):
            package.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / "omascope" / f"{name}.py", package / f"{name}.py")
        (package / "backend.py").write_text(FIXTURE_BACKEND, encoding="utf-8")
        yield work


def run(work, requests):
    wire = b"".join(message if isinstance(message, bytes) else
                    json.dumps(message).encode() + b"\n" for message in [*HELLO, *requests])
    result = subprocess.run([sys.executable, "-B", "-m", "omascope"], cwd=work,
                            input=wire, capture_output=True, timeout=25, check=True,
                            env={"PATH": os.defpath, "HOME": str(work)})
    if result.stderr:
        raise AssertionError(result.stderr)
    return result.stdout.decode("ascii")


class TestMcp(unittest.TestCase):
    def setUp(self):
        self.work = self.enterContext(fixture())

    def exchange(self, *requests):
        raw = run(self.work, requests)
        replies = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual([reply["id"] for reply in replies],
                         [1] + [r["id"] if isinstance(r, dict) else None for r in requests])
        return replies[1:]

    def calls(self):
        log = self.work / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def assert_tool_error(self, response, contains):
        result = response["result"]
        self.assertIs(result["isError"], True)
        self.assertIn(contains, result["content"][0]["text"])

    def test_exact_discovery_and_composed_execution(self):
        listed, discovered, filtered, absent, executed = self.exchange(
            request(2, "tools/list"), tool(3, "search"), tool(4, "search", query="SEARCHtext"),
            tool(5, "search", query="bash"), tool(6, "execute", code=CHAIN),
        )
        self.assertEqual([item["name"] for item in listed["result"]["tools"]], ["search", "execute"])
        discovery = discovered["result"]["structuredContent"]
        self.assertEqual([item["signature"] for item in discovery["apis"]], [
            "listRoots(args?: {}) -> object",
            "listDir(args?: { path?: string, scope?: string, limit?: integer }) -> object",
            "findFiles(args: { query: string, scope?: string, limit?: integer, ext?: string, pathContains?: string }) -> object",
            "searchText(args: { query: string, scope?: string, limit?: integer, ext?: string, pathContains?: string }) -> object",
            "readLines(args: { path: string, start?: integer, count?: integer, offset?: integer, scope?: string }) -> object",
            "readDocument(args: { path: string, scope?: string, pages?: string, ocr?: boolean, start?: integer, count?: integer, offset?: integer }) -> object",
            "gitStatus(args?: { path?: string, scope?: string }) -> object",
            "gitLog(args?: { path?: string, scope?: string, limit?: integer }) -> object",
            "gitDiff(args?: { path?: string, scope?: string, staged?: boolean, file?: string, limit?: integer }) -> object",
            "systemHealth(args?: {}) -> object",
            "userServices(args?: { filter?: string, failedOnly?: boolean, limit?: integer }) -> object",
            "serviceLogs(args: { unit: string, lines?: integer }) -> object",
            "readClipboard(args?: { maxChars?: integer }) -> object",
        ])
        self.assertEqual(json.loads(discovered["result"]["content"][0]["text"]), discovery)
        self.assertEqual(filtered["result"]["structuredContent"], {"apis": [discovery["apis"][3]]})
        self.assertEqual(absent["result"]["structuredContent"], {"apis": []})
        self.assertEqual(executed["result"]["structuredContent"], {"result": ["FIXTURE NEEDLE"]})
        self.assertEqual(self.calls(), [
            ["listRoots", {}],
            ["listDir", {"path": "/fixture", "limit": 5}],
            ["findFiles", {"query": "demo", "scope": "home", "limit": 1, "ext": "txt"}],
            ["searchText", {"query": "needle", "limit": 1, "pathContains": "demo.txt"}],
            ["readLines", {"path": "/fixture/demo.txt", "start": 2, "count": 1}],
        ])

    def test_only_typed_calls_cross_broker(self):
        wrong = ["findFiles({query: 12})", "searchText({query: 'x', limit: true})",
                 "readLines({path: 'x', count: 2.5})", "readLines({path: 'x', scope: 1})",
                 "findFiles({query: 'x', shell: 'uname'})", "findFiles({query: 'é'.repeat(5000)})"]
        denied, backend_error, scope = self.exchange(
            tool(2, "execute", code="return [" + ",".join(
                "(() => {try {" + expr + "} catch(e) {return e.message;}})()" for expr in wrong
            ) + "];"),
            tool(3, "execute", code="return readLines({path:'/elsewhere.txt'});"),
            tool(4, "execute", code="return findFiles({query:'demo',scope:'system'});"),
        )
        errors = denied["result"]["structuredContent"]["result"]
        self.assertEqual(errors, ["Invalid arguments for local file API"] * 5 +
                         ["API arguments exceed the byte limit"])
        self.assertEqual(backend_error["result"]["structuredContent"]["result"]["error"]["code"],
                         "outside_scope")
        self.assertTrue(scope["result"]["structuredContent"]["result"]["results"])
        self.assertEqual(self.calls(), [["readLines", {"path": "/elsewhere.txt"}],
                                        ["findFiles", {"query": "demo", "scope": "system"}]])

    def test_no_ambient_js_apis(self):
        globals_check = """return ['process','require','fetch','XMLHttpRequest','WebSocket','std','os',
           'load','read','print','console','Worker','__omascope_bridge'].map(k=>typeof globalThis[k]);"""
        entries = [globals_check, "return require('child_process').execSync('true');",
                   "return fetch('http://127.0.0.1:9');", "return import('std');",
                   "return new Promise(() => {});"]
        values = self.exchange(*(tool(i, "execute", code=entry) for i, entry in enumerate(entries, 2)))
        self.assertEqual(values[0]["result"]["structuredContent"]["result"], ["undefined"] * 13)
        for value, detail in zip(values[1:], ["require", "fetch", "JavaScript failed", "Asynchronous results"]):
            self.assert_tool_error(value, "JavaScript failed")
            self.assert_tool_error(value, detail)
        self.assertEqual(self.calls(), [])

    def test_kernel_filter_denies_ambient_syscalls(self):
        # Trust this Python probe, not any JS eval; check actual syscall errors from the same filter.
        probe = r"""
import errno, os, socket, sys
sys.path.append(sys.argv[1])
from _worker import restrict_syscalls
restrict_syscalls()
for operation in (lambda: os.open('/dev/null', os.O_RDONLY), socket.socket,
                  lambda: os.execve('/usr/bin/true', ['true'], {})):
    try:
        operation()
    except PermissionError as exc:
        assert exc.errno == errno.EPERM
    else:
        raise AssertionError('unexpected syscall success')
print('file-open, socket, exec denied', flush=True)
"""
        response = subprocess.run([sys.executable, "-I", "-B", "-c", probe,
                                   str(self.work / "omascope")], timeout=5,
                                  capture_output=True, check=True, env={})
        self.assertEqual(response.stdout, b"file-open, socket, exec denied\n")

    def test_cpu_wall_memory_size_and_call_bounds(self):
        start = time.monotonic()
        replies = self.exchange(*[tool(i, "execute", code=entry) for i, entry in enumerate([
            "while (true) {}",
            "return findFiles({query:'fixture-stall'});",
            "return Array(32*1024*1024).fill(0);",
            "return 'x'.repeat(300000);",
            "return findFiles({query:'fixture-overflow'});",
            "for(let i=0;i<25;i++) findFiles({query:'demo'});",
            " " * 17000,
            "return 42;",
        ], 2)])
        self.assertLess(time.monotonic() - start, 22)
        for reply, error in zip(replies, ["timed out", "wall limit", "resource limit", "output limit",
                                          "JavaScript failed", "API call limit", "at most 16 KiB"]):
            self.assert_tool_error(reply, error)
        self.assertEqual(replies[-1]["result"]["structuredContent"], {"result": 42})
        self.assertEqual(self.calls().count(["findFiles", {"query": "demo"}]), 24)

    def test_missing_isolation_fails_closed_before_backend(self):
        # Alter only a disposable fixture copy to simulate an unavailable libseccomp.
        worker = self.work / "omascope/_worker.py"
        source = worker.read_text(encoding="utf-8")
        worker.write_text(source.replace("libseccomp.so.2", "libseccomp-does-not-exist.so.2"),
                          encoding="utf-8")
        failed, _ = self.exchange(tool(2, "execute", code=CHAIN), tool(3, "search"))
        self.assert_tool_error(failed, "isolation unavailable")
        self.assertEqual(self.calls(), [])

    def test_invalid_stdio_recovery(self):
        malformed, oversize, unknown, good = self.exchange(
            b"not json\n", b"x" * 270000 + b"\n", request(2, "missing"), request(3, "ping"),
        )
        self.assertEqual([msg["error"]["code"] for msg in (malformed, oversize, unknown)],
                         [-32700, -32700, -32601])
        self.assertEqual(good["result"], {})


if __name__ == "__main__":
    if sys.argv[1:] == ["--transcript"]:
        with fixture() as work:
            print(run(work, [request(2, "tools/list"), tool(3, "search"), tool(4, "execute", code=CHAIN),
                             tool(5, "execute", code="return require('child_process').execSync('true');"),
                             tool(6, "execute", code="return fetch('http://127.0.0.1:9');"),
                             tool(7, "execute", code="while (true) {}"), request(8, "ping")]), end="")
    else:
        unittest.main()

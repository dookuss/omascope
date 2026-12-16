# Local Code Mode MCP (stdio)

Run from the trusted checkout containing `omascope/backend.py`. This server does not listen on a network port, register itself with a client, or install system packages.

## Stage and run on Linux / Omarchy (Arch x86-64)

Prerequisites: CPython 3.11+ with `venv`/pip, Linux seccomp support and `libseccomp.so.2`. On Arch these correspond to `python` and `libseccomp`; `fd` and `ripgrep` are required on the trusted backend `PATH` for the integrated searches. Confirm existing packages with `pacman -Q python libseccomp fd ripgrep`. These instructions assume those prerequisites are already available; do not install system packages as part of fixture verification. If the host Python cannot seed pip, use an already-available `virtualenv` (Arch package `python-virtualenv`) or an isolated CPython with `ensurepip`.

```sh
cd /absolute/path/to/omascope
python3 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements.txt
.venv/bin/python -m pip check
```

The pin is the maintained QuickJS-NG engine with Python bindings (`import quickjs`). Its x86-64 Linux `abi3` wheel works with supported CPython versions without a compiler; do not substitute the similarly named `quickjs` distribution in this environment. For offline staging, acquire a compatible wheel ahead of time and add `--no-index --find-links /absolute/path/to/wheelhouse` to the venv install command. A rolling Python upgrade may require recreating the venv. If a compatible wheel or seccomp is unavailable, do not bypass isolation.

For a stdio client, set `command` to the absolute path of `.venv/bin/python`, `args` to `["-B", "-m", "omascope"]`, and the working directory to the checkout. If the client cannot set `cwd`, set `PYTHONPATH` to the absolute checkout in the **trusted launcher** environment only. Stdio uses one UTF-8 JSON-RPC object per newline, not HTTP or `Content-Length` headers; send `initialize`, then `notifications/initialized`, then `tools/list` or `tools/call`. Stdout is protocol-only. To start the same entry point from a shell, run `.venv/bin/python -B -m omascope` in the checkout; it waits for stdio input.

## Tools

- `search({query?})` discovers the **API**, not files. It matches case-insensitive terms against signatures and descriptions, returning `{apis: [...]}`. Missing or empty `query` lists all five.
- `execute({code})` runs a synchronous JavaScript **function body**. Use `return` to send JSON data back as `{result: ...}`; no return gives `null`. Tool results include MCP text plus structured data on success. Sandbox failures are tool errors (`isError: true`) with sanitized single-line JS error messages, while backend policy/error dictionaries remain normal JavaScript objects so the snippet can handle them. Top-level Promise/thenable results are rejected; no asynchronous jobs are run.

Only these JavaScript functions can access the host:

```text
listRoots(args?: {}) -> object
listDir(args?: {path?: string, scope?: string, limit?: integer}) -> object
findFiles({query: string, scope?: string, limit?: integer, ext?: string, pathContains?: string}) -> object
searchText({query: string, scope?: string, limit?: integer, ext?: string, pathContains?: string}) -> object
readLines({path: string, start?: integer, count?: integer, offset?: integer, scope?: string}) -> object
readDocument({path: string, scope?: string, pages?: string, ocr?: boolean, start?: integer, count?: integer, offset?: integer}) -> object
gitStatus(args?: {path?: string, scope?: string}) -> object
gitLog(args?: {path?: string, scope?: string, limit?: integer}) -> object
gitDiff(args?: {path?: string, scope?: string, staged?: boolean, file?: string, limit?: integer}) -> object
systemHealth(args?: {}) -> object                 // opt-in (capabilities.health)
userServices(args?: {filter?: string, failedOnly?: boolean, limit?: integer}) -> object  // opt-in
serviceLogs({unit: string, lines?: integer}) -> object                                    // opt-in
readClipboard(args?: {maxChars?: integer}) -> object  // opt-in (capabilities.clipboard)
```

For example:

```js
const hits = searchText({query: 'project title', limit: 3});
if (hits.error || !hits.results.length) return hits;
const first = hits.results[0];
return readLines({path: first.path, start: first.line, count: 5});
```

The broker validates the exact method and argument shape, then forwards to `omascope.backend.call`; it never substitutes a looser path policy. `findFiles`/`searchText` accept the backend's default home/selected roots, narrower roots, and explicit `scope: "system"` with normal exclusions. Pass the same scope to read a search result; all operations enforce backend policy. See [BACKEND.md](BACKEND.md) for backend response shapes and scope policy. No MCP authorization layer overrides the local account or backend configuration; grant this tool only to trusted local clients and select narrow roots when appropriate.

## Isolation and limits

Each request creates a fresh QuickJS-NG VM in an isolated Python child with no inherited launcher environment, no backend import, and only its private pipes and a null stderr. Before accepting source it applies Linux seccomp (default deny; no filesystem opens, sockets, new processes, or exec), process CPU/address-space limits, and QuickJS heap and stack limits. There are no shell, networking, module loading, filesystem, or Python reflection APIs inside JavaScript. Ordinary ECMAScript remains available. A different, trusted broker process makes only validated read-only backend calls and enforces the IPC limits. The MCP supervisor cuts off the disposable process group rather than waiting indefinitely even when a backend call stalls. Missing runtime/filter support is an execution error; there is no Node, shell, or in-process fallback. This boundary does not sandbox the trusted checkout, interpreter, or backend itself; it assumes a trusted kernel and local package installation.

Limits per execution: 16 KiB UTF-8 source, at most 24 broker calls, up to 8 KiB per encoded arguments frame, and up to 256 KiB per encoded IPC frame including result. The VM has a 32 MiB heap and 256 KiB VM stack with a 256 MiB process address-space ceiling. The CPU soft limit is 2 seconds, the CPU hard limit 3 seconds, and the supervisor's wall timeout is 12 seconds. Narrow broad calls or split work across separate executions; a timed-out script does not return a partial result. JSONL MCP requests are also capped at 256 KiB.

## Disposable proof (no live backend)

```sh
.venv/bin/python -B -m unittest discover -s tests -p test_mcp.py -v
.venv/bin/python -B tests/test_mcp.py --transcript
```

The suite and transcript invoke the real stdio entry point and real isolated engine against a disposable fixture backend, not the user's files. The transcript contains protocol negotiation, exact discovery, a composed call returning `FIXTURE NEEDLE`, rejected shell and network access, a CPU timeout, and a subsequent ping. The suite also tests syscall denials, stalled backend timeout, typed IPC, bounds, and fail-closed startup. Use this same check on the staged PC to verify its seccomp/kernel and wheel before any client registration.

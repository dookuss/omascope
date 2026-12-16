# OmaScope

**A native Omarchy bar widget and `libseccomp`-jailed Code Mode MCP server that lets AI agents safely inspect your PC — files, PDFs/DOCX/OCR, Git repos, opt-in PC health, and clipboard — under live one-click control.**

[![Omarchy 4.5+](https://img.shields.io/badge/Omarchy-4.5%2B-informational)](#install)
[![License: MIT](https://img.shields.io/badge/License-MIT-success)](LICENSE)
[![Zero Daemons](https://img.shields.io/badge/Daemons-0-brightgreen)](#security--isolation)
[![Sandbox](https://img.shields.io/badge/Sandbox-QuickJS--NG%20%2B%20libseccomp-blue)](#security--isolation)

![OmaScope preview](preview.png)

---

## Why OmaScope vs. native Omarchy search?

Native Omarchy search (launcher, `fd`, `rg`) is built for **you** sitting at the keyboard. **OmaScope** is built for **AI agents** (local or remote over SSH / Tailscale):

- **Safe read-only access instead of full shell access:** Never hand an agent `.ssh`, browser profiles, `.env` secrets, or write/delete permissions just so it can find a file. Flip switches next to the exact repos you want exposed — or hit **Off (0)** as an instant kill-switch.
- **One turn instead of ten (~90% fewer tokens):** Instead of an agent firing 8 separate search/read calls and dumping raw files into context, OmaScope exposes **only 2 MCP tools** (`search` + `execute`). The agent runs one small synchronous JavaScript snippet inside a fresh QuickJS-NG sandbox, filters/extracts locally, and returns only the compact JSON answer — usually in **~200–400ms**.
- **Works locally or across devices:** Connect local MCP clients over stdio or let an agent on your laptop/phone safely query your Omarchy desktop over SSH/Tailscale with zero open ports and zero background daemons.

---

## Features

- **Compact Omarchy bar icon (`󰍉`)** — blends into every Omarchy theme (dark, light, or transparent bar via `Commons.Color.popups`), dimmed when Off, with hover status tooltip and live i18n (`i18n/en.json`).
- **Live Repo Toggle Bar (`Scopes` tab)** — auto-discovers folders in `~/Projects`, supports pinning any custom `/path` or `~/path`, flags privacy-excluded folders automatically, and applies changes immediately on the next MCP call (no client restart needed).
- **Read-Only Git Intelligence** — `gitStatus`, `gitLog`, `gitDiff` (`--no-optional-locks`, hooks/fsmonitor disabled, scoped strictly to enabled repos, private files stripped).
- **Safe PDF, DOCX & Scanned-PDF OCR** — `readDocument` parses `.docx` in stdlib Python, pipes `.pdf` bytes via `memfd` into `pdftotext` (never passing host paths), and automatically falls back to `pdftoppm` + `tesseract` OCR for scanned/pictured PDFs and images.
- **Opt-In PC Health & Clipboard (`Tools` tab)** — both **OFF by default**. Toggle `systemHealth` / `userServices` / `serviceLogs` or plain-text `readClipboard` (`wl-paste`) on only when you want them.
- **Live Agent Activity Feed** — see every MCP call's tools, call count, latency, and status in a bounded local ring buffer (`~/.local/state/omascope/activity.jsonl`).

---

## Install

### 1. Add the Omarchy shell plugin

```bash
omarchy plugin add https://github.com/dookuss/omascope --enable
```

> As with all Omarchy shell plugins, review the QML and helper source before enabling. OmaScope never modifies your MCP client configs, never opens network ports, and runs zero background daemons.

### 2. Prepare the isolated Python runtime (1 dependency: `quickjs-ng`)

Omarchy already ships `python`, `libseccomp`, `fd`, `ripgrep`, `git`, `poppler` (`pdftotext`/`pdftoppm`), `tesseract`, and `wl-clipboard`. Install the single Python dependency into a venv **outside** the plugin directory (so `omarchy plugin validate` stays symlink-free):

```bash
venv="$HOME/.local/share/omascope/venv"
python3 -m venv "$venv"
"$venv/bin/python" -m pip install --only-binary=:all: -r "$HOME/.config/omarchy/plugins/io.github.dookuss.omascope/requirements.txt"
```

---

## Connect an MCP Client

Open **OmaScope (`󰍉`) → Connect** in your Omarchy bar to copy a ready-to-paste JSON snippet for your client (`mcpServers`):

### Local stdio

```json
{
  "omascope": {
    "command": "/home/<user>/.config/omarchy/plugins/io.github.dookuss.omascope/scripts/omascope-stdio",
    "args": []
  }
}
```

### Remote over SSH / Tailscale

```json
{
  "omascope": {
    "command": "ssh",
    "args": [
      "-T",
      "-o",
      "BatchMode=yes",
      "omarchy-pc",
      "exec '/home/<user>/.config/omarchy/plugins/io.github.dookuss.omascope/scripts/omascope-stdio'"
    ]
  }
}
```

### Example 1-shot Code Mode call

```js
const { roots, capabilities } = listRoots();
const repos = roots.slice(0, 5).map(r => ({
  repo: r,
  status: gitStatus({ path: r }),
  recent: gitLog({ path: r, limit: 3 }).commits
}));
const spec = readDocument({ path: "~/Projects/my-app/SPEC.pdf", pages: "1-2", count: 20 });
return { capabilities, repos, specPreview: spec.lines };
```

---

## Security & Isolation

```text
MCP Client (stdio JSON-RPC)
   │
   ▼
[1] Supervisor (omascope/__main__.py + _sandbox.py)
   │  • Only 2 tools: search + execute
   │  • 16 KiB source cap, 256 KiB frame cap, 12s wall-clock killpg
   ▼
[2] Trusted Broker (omascope/_broker.py + backend.py)
   │  • Validates exact typed schemas (max 24 calls/run)
   │  • O_PATH | O_NOFOLLOW traversal + statx(STATX_MNT_ID) mount checks
   │  • Hard-blocks symlinks, hardlinks (st_nlink != 1), vaults, .ssh, .env, DBs
   │  • Streams screened bytes over memfd to rg / pdftotext / tesseract
   ▼
[3] Isolated Worker (omascope/_worker.py)
      • Fresh python -I -B child, cwd="/", env={}, close_fds=True
      • RLIMIT_CORE=0, RLIMIT_AS=256 MiB, RLIMIT_CPU=2s/3s, QuickJS 32 MiB heap
      • Default-deny libseccomp TSYNC filter (15 syscalls) loaded BEFORE user JS
```

---

## Benchmarks (Arch Linux / Btrfs)

| Workload | Time | Notes |
| --- | --- | --- |
| `findFiles` across `~/Projects` (`statx` + BFS) | **105 ms** | Visible directories breadth-first before dotfiles |
| `searchText` across `~/Projects` | **174 ms** | In-place C pre-scan + `memfd` `rg` isolation |
| 7-call multi-capability Code Mode run (`git` + PDF + DOCX + policy) | **241 ms** | Single round-trip, ~528 tokens total |
| Scanned PDF OCR (page 1 via `pdftoppm` + `tesseract`) | **974 ms** | Automatic fallback when PDF text layer is empty |

---

## Validation & Tests

```bash
# Plugin manifest & QML checks
omarchy plugin validate "$PWD"
qmllint -I "$OMARCHY_PATH/shell" BarWidget.qml SearchPanel.qml

# Disposable fixture test suites (never touch live user files)
"$HOME/.local/share/omascope/venv/bin/python" -B -m unittest discover -s tests -p test_mcp.py -v
"$HOME/.local/share/omascope/venv/bin/python" -B -m unittest discover -s tests -p test_backend.py -v
"$HOME/.local/share/omascope/venv/bin/python" -B scripts/test-plugin.py
```

## Removal

```bash
omarchy plugin remove io.github.dookuss.omascope
rm -rf ~/.local/share/omascope ~/.config/omascope ~/.local/state/omascope
```

## Deep-Dive Docs

- [PLUGIN.md](PLUGIN.md) — Bar widget, scopes, and local/SSH setup
- [MCP.md](MCP.md) — Code Mode protocol, JS API signatures, and isolation limits
- [BACKEND.md](BACKEND.md) — Filesystem traversal, mount/privacy policy, and budgets

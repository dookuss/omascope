# Local search backend contract

`omascope.backend.call(name, args)` returns a JSON-compatible dict. Searches accept nonempty, case-insensitive literal queries up to 512 UTF-8 bytes (no regex, glob, or control characters). `findFiles` matches basenames and relative path segments, walking visible directories breadth-first before hidden dot-directories. `searchText` centers long-line (>2 KiB) snippets around the match, and `readLines` accepts an optional 0-based `offset` to page across long lines. Result ordering is unspecified, not a completeness or ranking guarantee.

| Call | Args | Successful response |
| --- | --- | --- |
| `listRoots` | *(none)* | `{roots: [path], explicit, systemAllowed}` |
| `listDir` | `path?`, `scope?`, `limit?` | `{path, entries: [{name, path, type, size?}], truncated}` |
| `findFiles` | `query`, `scope?`, `limit?`, `ext?`, `pathContains?` | `{results: [{path}], truncated}` |
| `searchText` | `query`, `scope?`, `limit?`, `ext?`, `pathContains?` | `{results: [{path, line, text}], truncated}` |
| `readLines` | `path`, `start?`, `count?`, `offset?`, `scope?` | `{path, lines: [{line, text}], truncated}` |

Paths returned are absolute; `line` and `start` are 1-based. Defaults are `limit=50`, `start=1`, `count=50`; positive limits/counts above 200 are clamped. `readLines` and `listDir` with a relative or omitted path need exactly one active root; absolute paths and `~/…` are also accepted. Optional `ext` accepts comma-separated file extensions (e.g. `"py,ts"`) and `pathContains` applies a case-insensitive literal path filter before scanning or spawning tools. No `..`, NUL, or control characters in paths. `searchText` cannot match across a newline. Invalid requests or unavailable resources return `{error: {code, message}}`, with no raw subprocess stderr or filesystem exception text. `truncated` means a time/work/size/result boundary was reached or a returned line was clipped; narrow a search or request a different range to continue. Results already accepted are retained when a search budget expires.

An empty result with `truncated: true` is inconclusive: unvisited files or omitted matches can contain hits. Even without truncation, results cover only visible, supported files within the active scope, not a filesystem snapshot or an index.

## Scope and privacy

- No scope (or `"home"`) uses the folder picker's roots, or the account home when no config exists. The config is `$XDG_CONFIG_HOME/omascope/config.json` (default `~/.config/omascope/config.json`), containing `{"roots":["/absolute/directory", ...]}`. An empty array selects no directories; invalid or inaccessible explicit configuration does not silently broaden the scope. Roots outside home can be set locally in this file.
- An absolute `scope` path or `~/…` narrows one active root. `"system"` selects `/` only when no config exists; otherwise it honors the configured list, including an empty list and an explicitly configured `/`. An unreadable or invalid config fails closed for `"system"` too. If you found an out-of-home result using system scope without a config, pass `scope: "system"` to `readLines` as well.
- Linux only. Directory traversal and opens use descriptors and do not follow symlinks. Unknown, virtual, remote, and subtree-bind mounts are excluded (Btrfs local subvolumes are supported); so are special files, multi-linked files (alias protection), caches, credential/key paths (including OpenCode `auth.json`, rclone `rclone.conf`, and similar auth files), Hermes/vault/staff or financial stores, and database formats. An explicit root cannot override exclusions. `searchText` passes only screened file bytes on stdin to `rg`, never file paths.
- This is a conservative local path/format policy, not a content classifier or a sandbox against the local account. A copied secret in an otherwise ordinary text file can still be returned. Use a narrow folder selection for sensitive environments.

## Bounds and formats

A call has a 3-second cooperative budget (including child timeouts), with up to 12,000 walked entries and depth 32 relative to a root, 1 MiB per text file, 16 MiB total file reads, 512 KiB total child output, and 64 KiB serialized response size. Returned line snippets have at most 2 KiB of UTF-8 text. The folder config accepts up to 32 directories and 32 KiB. Search may skip files after hitting a budget. The deadline bounds subprocesses and is checked between local filesystem calls; it cannot interrupt a stalled kernel disk I/O call.

Content methods handle UTF-8 plain text (including ordinary source/config/Markdown and LF/CRLF), not binary data, compressed files, PDF text layers, Office documents, images, or scanned documents; there is no parser, decompression, or OCR. Safe document names can still appear in `findFiles`. Needs `fd` (or `fdfind`) and `rg` on the trusted process `PATH`; `readLines` needs neither. Tests: `python3 -m unittest discover -s tests -p test_backend.py -v`, with both tools on `PATH` and `TMPDIR` on a supported local filesystem if the system temp directory is on tmpfs.

## Filename search fixture

The backend walks the real directory tree with its descriptor and mount checks. It projects only screened candidate basenames into bounded batches of empty placeholders so `fd` never traverses the original tree. For an ASCII query, an ASCII name that cannot match is rejected before projection. All Unicode matching is left to `fd`. The nested-project regression has 8,193 visible files and a denied lookalike, and asserts that exactly one basename is projected for the selective hit and none for the miss.

On the Omarchy PC with native `fd` 10.5.0, that fixture shape took about 0.50 s for one hit (one launch, one projected basename), 0.48 s for a miss (no launch), and 0.03 s for a broad query (50 results, `truncated: true`). These are single fixture measurements, not timing or completeness guarantees for other trees.

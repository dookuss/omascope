# OmaScope for Omarchy

**OmaScope** is an Omarchy 4.5+ shell bar widget (`io.github.dookuss.omascope`). Click it to see the default search folders or copy a local/SSH stdio connection example. The popout uses Omarchy's own bar, panel, and theme components. It does not add MCP servers to any client, start a daemon, listen on a port, or install anything. Like other Omarchy shell plugins, its QML and helper run as your desktop user; review their source before enabling it.

## Validate the checkout without installing

From the root of the integrated checkout:

```sh
omarchy plugin validate "$PWD"
qmllint -I "$OMARCHY_PATH/shell" BarWidget.qml SearchPanel.qml
python3 scripts/test-plugin.py
```

The first command validates the root manifest and entry-point layout; the latter two check QML and exercise scope/launcher behavior. On a host without Omarchy, you can run `bin/omarchy-plugin-validate` from a checkout of the official [Omarchy source](https://github.com/omacom/omarchy) against this directory. None of these checks registers the plugin or changes `shell.json`. There are no install hooks. Discovery, placement, click/Escape and clipboard behavior in the real Omarchy Wayland session still warrant a separate, authorized runtime check. See the [Shell Plugins manual](https://omarchy.org/manual/shell-plugins/) for installation and enablement after review.

## Scopes

1. Open **OmaScope → Scopes**. The bar button shows the live count (`Home`, `Off`, or the number of enabled folders). The panel lists discovered folders from `~/Projects` alongside any custom pinned folders, with one-click live toggles and a filter/add bar.
2. Toggle individual repos on or off, click **Off (0)** as an instant kill-switch (`roots: []`), paste `/path` or `~/path` to pin and enable a custom folder, or open **Raw list** to edit paths directly. Changes apply immediately on the next MCP call—no client restart is required. Folders excluded by the backend's privacy policy are marked and cannot be toggled on.
3. A saved empty list disables all folder search; it does not revert to Home. A malformed file is shown as an error rather than overwritten or treated as Home. Repair it separately, then reload.

The shared config is `~/.config/omascope/config.json` (with optional `ui.json` for workspace/pinned folders and `capabilities.json` for the **Tools** tab toggles: `git`, `documents`, `ocr`, and opt-in `health` / `clipboard`), or under `$XDG_CONFIG_HOME/omascope/` if `XDG_CONFIG_HOME` is an absolute path. Recent MCP activity is logged in a bounded ring buffer at `~/.local/state/omascope/activity.jsonl` and shown in the **Tools** tab. Use the same account and config environment for the shell and local server:

```json
{"roots": ["/home/alex/Projects/notes", "/home/alex/Documents/reference"]}
```

A saved folder list limits **all** searches, including `scope: "system"`; an empty saved list grants no folders. Without a config, an explicit system search can start at `/` subject to backend exclusions. Omarchy's editor intentionally does not write `/` as a default root. Choose only folders you want the MCP client to be able to search; see [BACKEND.md](BACKEND.md) for exclusions and limits.

## Server prerequisites — local or remote

The server needs Python 3, the Python dependencies in `requirements.txt`, and the backend's `fd` (or `fdfind`) and `rg` on the server host's `PATH`. From the integrated checkout, you can prepare an isolated interpreter **outside** the plugin folder:

```sh
venv="$HOME/.local/share/omascope/venv"
python3 -m venv "$venv"
"$venv/bin/python" -m pip install -r requirements.txt
```

Don't put a symlink-containing venv inside the plugin checkout: Omarchy's validator rejects symlinks. The launcher uses `OMASCOPE_PYTHON` if supplied (absolute interpreter path or command on `PATH`), then the venv above if available, otherwise `python3`. It switches to its own checkout before executing `python -m omascope`, so the client's working directory does not matter. It doesn't print a banner or redirect protocol data. Use the absolute launcher path in the client; Python dependency setup is manual and only needed on the server host.

### Local stdio

Use **Connect → Local stdio → Copy JSON**. Merge the displayed entry into your client's MCP servers map (often `mcpServers`); consult the client for its exact config syntax. Example entry:

```json
{
  "omascope": {
    "command": "/absolute/path/to/checkout/scripts/omascope-stdio",
    "args": []
  }
}
```

### SSH stdio

Use **Connect → SSH stdio → Copy JSON**. Place the integrated checkout and dependencies on the SSH host first. Replace `search-host` with an SSH alias (or `user@host`), and replace the last argument's path with the absolute launcher path **on that host**. For a path containing spaces, retain remote-shell quoting as shown. If using a nondefault remote interpreter, set `OMASCOPE_PYTHON` on the server side or prefix the remote command with a quoted assignment, e.g. `OMASCOPE_PYTHON='/path/to/venv/bin/python' exec '/path/to/repo/scripts/omascope-stdio'`.

```json
{
  "omascope": {
    "command": "ssh",
    "args": ["-T", "-o", "BatchMode=yes", "search-host", "exec '/absolute/path/on/remote/repo/scripts/omascope-stdio'"]
  }
}
```

Verify the SSH host key and arrange working noninteractive authentication beforehand. `-T` avoids a pseudo-terminal and `BatchMode=yes` avoids auth prompts contaminating the stream. The remote login shell must not print startup text to stdout for noninteractive commands. SSH runs the MCP server under the remote account; it reads **that account's** folder config on the server, not the config from the local widget. Edit or view the remote config on that host. Neither the widget nor the launcher opens SSH itself or modifies agent, SSH, or Omarchy settings.

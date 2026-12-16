"""One interface for discovery and broker-side argument validation."""

API = {
    "listRoots": (
        "List active search roots, scope mode, and enabled capability flags.", {}, {},
    ),
    "listDir": (
        "List direct allowed subdirectories and regular files in a directory.", {},
        {"path": str, "scope": str, "limit": int},
    ),
    "findFiles": (
        "Find file paths by name or path segment query.", {"query": str},
        {"scope": str, "limit": int, "ext": str, "pathContains": str},
    ),
    "searchText": (
        "Find matching text in local files with centered long-line snippets.", {"query": str},
        {"scope": str, "limit": int, "ext": str, "pathContains": str},
    ),
    "readLines": (
        "Read a bounded range of lines from a local plain-text file path.", {"path": str},
        {"start": int, "count": int, "offset": int, "scope": str},
    ),
    "readDocument": (
        "Extract text from a local PDF (with automatic scanned-PDF OCR fallback), DOCX, or image.",
        {"path": str},
        {"scope": str, "pages": str, "ocr": bool, "start": int, "count": int, "offset": int},
    ),
    "gitStatus": (
        "Read-only git branch, ahead/behind, staged, modified, and untracked summary for an allowed repo.",
        {}, {"path": str, "scope": str},
    ),
    "gitLog": (
        "Read-only recent git commit history for an allowed repo.",
        {}, {"path": str, "scope": str, "limit": int},
    ),
    "gitDiff": (
        "Read-only bounded git diff and stat for an allowed repo or file.",
        {}, {"path": str, "scope": str, "staged": bool, "file": str, "limit": int},
    ),
    "systemHealth": (
        "Opt-in read-only PC uptime, load average, RAM, disk space, and Hyprland workspaces.",
        {}, {},
    ),
    "userServices": (
        "Opt-in read-only list of user systemd services (supports filter and failedOnly).",
        {}, {"filter": str, "failedOnly": bool, "limit": int},
    ),
    "serviceLogs": (
        "Opt-in read-only recent journalctl log lines for a user systemd service unit.",
        {"unit": str}, {"lines": int},
    ),
    "readClipboard": (
        "Opt-in read-only plain-text Wayland clipboard snapshot.",
        {}, {"maxChars": int},
    ),
}


def discover(query):
    matches = []
    types = {str: "string", int: "integer", bool: "boolean"}
    for name, (description, required, optional) in API.items():
        args = ", ".join([f"{key}: {types[kind]}" for key, kind in required.items()]
                         + [f"{key}?: {types[kind]}" for key, kind in optional.items()])
        param = f"args?: {{ {args} }}" if not required and args else ("args?: {}" if not args else f"args: {{ {args} }}")
        signature = f"{name}({param}) -> object"
        if all(term in f"{signature} {description}".casefold() for term in query.casefold().split()):
            matches.append({
                "name": name, "signature": signature, "description": description,
                "inputSchema": {
                    "type": "object", "additionalProperties": False,
                    "required": list(required),
                    "properties": {
                        key: {"type": types[kind]} for key, kind in (required | optional).items()
                    },
                },
            })
    return {"apis": matches}


def valid_args(name, args):
    if not isinstance(name, str) or name not in API or not isinstance(args, dict):
        return False
    _, required, optional = API[name]
    fields = required | optional
    if not required.keys() <= args.keys() <= fields.keys():
        return False
    for key, value in args.items():
        if type(value) is not fields[key]:
            return False
        if isinstance(value, str):
            if "\0" in value:
                return False
            try:
                value.encode("utf-8")
            except UnicodeError:
                return False
    return True

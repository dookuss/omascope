"""Run the local Code Mode server over MCP newline-delimited stdio."""

import sys

from ._api import discover
from ._sandbox import ExecutionError, execute
from ._wire import CODE_BYTES, FRAME_BYTES, dumps, loads

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TOOLS = [
    {
        "name": "search",
        "description": "Discover typed local file APIs by name or description; this does not read files.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
            "query": {"type": "string", "maxLength": 256, "description": "Omit or leave empty for all APIs."},
        }},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "execute",
        "description": "Run a bounded synchronous JavaScript function body. Use explicit return for JSON output. "
                       "Call search() to discover typed read-only local APIs (files, PDF/DOCX/OCR, git, opt-in PC health and clipboard).",
        "inputSchema": {"type": "object", "required": ["code"], "additionalProperties": False,
                        "properties": {"code": {"type": "string", "maxLength": CODE_BYTES}}},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
]


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _result(request_id, value):
    return {"jsonrpc": "2.0", "id": request_id, "result": value}


def _tool_result(value=None, *, error=None):
    if error is not None:
        return {"content": [{"type": "text", "text": error}], "isError": True}
    return {"content": [{"type": "text", "text": dumps(value)}], "structuredContent": value}


class Server:
    def __init__(self):
        self.negotiated = False
        self.initialized = False

    def handle(self, request):
        if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
                or not isinstance(request.get("method"), str)):
            return _error(None, -32600, "Invalid Request")
        request_id = request.get("id")
        method = request["method"]
        if "id" not in request:
            if method == "notifications/initialized" and self.negotiated:
                self.initialized = True
            return None
        if type(request_id) not in (str, int):
            return _error(None, -32600, "Invalid Request ID")
        params = request.get("params", {})
        if not isinstance(params, dict):
            return _error(request_id, -32602, "Expected object params")
        if method == "ping":
            return _result(request_id, {})
        if method == "initialize":
            version = params.get("protocolVersion")
            if self.negotiated or not isinstance(version, str):
                return _error(request_id, -32602, "Invalid initialize request")
            self.negotiated = True
            return _result(request_id, {
                "protocolVersion": version if version in PROTOCOLS else PROTOCOLS[0],
                "serverInfo": {"name": "omascope", "version": "1.0.0"},
                "capabilities": {"tools": {}},
            })
        if not self.initialized:
            return _error(request_id, -32002, "Server not initialized")
        if method == "tools/list":
            return _result(request_id, {"tools": TOOLS})
        if method != "tools/call":
            return _error(request_id, -32601, "Method not found")
        name, args = params.get("name"), params.get("arguments", {})
        if name not in ("search", "execute") or not isinstance(args, dict):
            return _error(request_id, -32602, "Unknown tool or invalid arguments")
        if name == "search":
            query = args.get("query", "")
            if args.keys() - {"query"} or not isinstance(query, str) or len(query) > 256:
                return _error(request_id, -32602, "Expected optional query string (max 256 characters)")
            return _result(request_id, _tool_result(discover(query)))
        if args.keys() != {"code"} or not isinstance(args["code"], str):
            return _error(request_id, -32602, "Expected JavaScript code string")
        try:
            return _result(request_id, _tool_result(execute(args["code"])))
        except ExecutionError as exc:
            return _result(request_id, _tool_result(error=str(exc)))


def main():
    server = Server()
    incoming, outgoing = sys.stdin.buffer, sys.stdout.buffer
    while raw := incoming.readline(FRAME_BYTES + 1):
        try:
            if len(raw) > FRAME_BYTES or not raw.endswith(b"\n"):
                while raw and not raw.endswith(b"\n"):
                    raw = incoming.readline(FRAME_BYTES + 1)  # Drain without retaining an oversized request.
                response = _error(None, -32700, "Invalid stdio frame size or terminator")
            else:
                response = server.handle(loads(raw))
        except (ValueError, RecursionError):
            response = _error(None, -32700, "Parse error")
        if response is not None:
            try:
                outgoing.write(dumps(response).encode("ascii") + b"\n")
                outgoing.flush()
            except BrokenPipeError:
                return


if __name__ == "__main__":
    main()

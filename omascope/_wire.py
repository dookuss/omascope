"""Small, bounded JSON-line framing used by stdio and both child processes."""

import json

CODE_BYTES = 16 * 1024
ARGS_BYTES = 8 * 1024
FRAME_BYTES = 256 * 1024
MAX_CALLS = 24


def _invalid_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def loads(data):
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    return json.loads(data, parse_constant=_invalid_constant)


def dumps(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def frame(value, limit=FRAME_BYTES):
    data = dumps(value).encode("ascii") + b"\n"
    if len(data) > limit:
        raise ValueError("JSON frame exceeds the byte limit")
    return data


def read_frame(stream, limit=FRAME_BYTES):
    data = stream.readline(limit + 1)
    if not data:
        raise EOFError
    if len(data) > limit or not data.endswith(b"\n"):
        raise ValueError("Invalid JSON frame size or terminator")
    return loads(data)

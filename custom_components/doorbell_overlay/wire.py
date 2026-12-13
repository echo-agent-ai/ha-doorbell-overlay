"""DBO1 packet framing. Validate the entire header before reading the body."""

import asyncio
import struct

PAIR, PAIRED, START, READY, STILL, FIRST, FRAME, PING, LIVE_END, STOP = range(1, 11)
MAX_JPEG = 524288
_HEADER = struct.Struct(">4sB16sII")
_SIZES = {PAIR: 6, PAIRED: 32, START: 36, READY: 0, FIRST: 0, PING: 0, LIVE_END: 0, STOP: 0}


class ProtocolError(ConnectionError):
    """Malformed packet or unexpected transition."""


def _validate(kind: int, sid: bytes, seq: int, size: int) -> None:
    if len(sid) != 16 or not any(sid) or not 1 <= seq <= 0xFFFFFFFF:
        raise ProtocolError
    if kind in (STILL, FRAME):
        if not 4 <= size <= MAX_JPEG:
            raise ProtocolError
    elif _SIZES.get(kind) != size:
        raise ProtocolError


def _validate_body(kind: int, body: bytes) -> None:
    if kind == PAIR and not body.isdigit():
        raise ProtocolError
    if kind == START and not 1 <= int.from_bytes(body[32:]) <= 3000:
        raise ProtocolError
    if kind in (STILL, FRAME) and not (
        body.startswith(b"\xff\xd8") and body.endswith(b"\xff\xd9")
    ):
        raise ProtocolError


def encode(kind: int, sid: bytes, seq: int, body: bytes) -> bytes:
    """Encode a single packet."""
    _validate(kind, sid, seq, len(body))
    _validate_body(kind, body)
    return _HEADER.pack(b"DBO1", kind, sid, seq, len(body)) + body


async def read(reader: asyncio.StreamReader, sid: bytes, seq: int, kind: int) -> bytes:
    """Receive only the next permitted server/client packet."""
    header = await reader.readexactly(_HEADER.size)
    version, actual_kind, actual_sid, actual_seq, size = _HEADER.unpack(header)
    if (version, actual_kind, actual_sid, actual_seq) != (b"DBO1", kind, sid, seq):
        raise ProtocolError
    _validate(kind, sid, seq, size)
    body = await reader.readexactly(size)
    _validate_body(kind, body)
    return body

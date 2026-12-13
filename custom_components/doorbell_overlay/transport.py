"""One fresh, leaf-pinned TLS connection per transaction."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
import hashlib
import hmac
import secrets
import ssl

from . import wire


class PinMismatch(ConnectionError):
    """The peer is not the confirmed receiver."""


class NoReady(ConnectionError):
    """Receiver closed without authenticating the session."""


def _sid() -> bytes:
    while not any(value := secrets.token_bytes(16)):
        pass
    return value


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        with suppress(OSError, TimeoutError):
            async with asyncio.timeout(0.25):
                await writer.wait_closed()
    finally:
        writer.transport.abort()


async def _connect(host: str, port: int):
    # No system trust roots or resumption: only the confirmed leaf establishes trust.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    async with asyncio.timeout(5):
        reader, writer = await asyncio.open_connection(host, port, ssl=context)
    leaf = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    if not leaf:
        await _close(writer)
        raise PinMismatch
    return reader, writer, hashlib.sha256(leaf).hexdigest()


async def probe(host: str, port: int) -> str:
    """Read the identity for human comparison without sending application data."""
    _, writer, digest = await _connect(host, port)
    await _close(writer)
    return digest


async def _pinned(host: str, port: int, pin: str):
    reader, writer, actual = await _connect(host, port)
    if not pin or not pin.isascii() or not hmac.compare_digest(actual, pin):
        await _close(writer)
        raise PinMismatch
    return reader, writer


async def pair(host: str, port: int, pin: str, code: str) -> bytes:
    """Redeem the one-time TV code over a newly pinned connection."""
    sid = _sid()
    packet = wire.encode(wire.PAIR, sid, 1, code.encode("ascii"))
    reader, writer = await _pinned(host, port, pin)
    try:
        writer.write(packet)
        async with asyncio.timeout(0.5):
            await writer.drain()
        async with asyncio.timeout(2):
            secret = await wire.read(reader, sid, 1, wire.PAIRED)
            if await reader.read(1):
                raise wire.ProtocolError
            return secret
    finally:
        await _close(writer)


class Link:
    """Serialize writes, but keep receiver loss and expiry independent of capture."""

    def __init__(
        self, host: str, port: int, pin: str, secret: bytes,
        deadline: float, allowed: Callable[[], bool],
    ) -> None:
        self._address = host, port, pin
        self._secret = secret
        self._allowed = allowed
        self._deadline = deadline
        self._lock = asyncio.Lock()
        self._seq = 0
        self._ready = False
        self._image_sent = False
        self.sid = _sid()

    async def __aenter__(self):
        loop = asyncio.get_running_loop()
        if not self._allowed() or loop.time() >= self._deadline:
            raise ConnectionAbortedError
        async with asyncio.timeout_at(self._deadline):
            self._reader, self._writer = await _pinned(*self._address)
        try:
            now = loop.time()
            remaining = int((self._deadline - now) * 1000)
            if remaining < 1:
                raise TimeoutError
            async with asyncio.timeout_at(min(now + 1, self._deadline)):
                await self.send(wire.START, self._secret + remaining.to_bytes(4))
                try:
                    await wire.read(self._reader, self.sid, 1, wire.READY)
                except asyncio.IncompleteReadError as exc:
                    if exc.partial:
                        raise wire.ProtocolError from None
                    raise NoReady from None
            self._ready = True
            self._ready_at = loop.time()
            return self
        except BaseException:
            await _close(self._writer)
            raise

    async def __aexit__(self, *_):
        try:
            with suppress(OSError, TimeoutError):
                await self.send(wire.STOP)
        finally:
            self._ready = False
            await _close(self._writer)

    async def send(self, kind: int, body: bytes = b"") -> int:
        """Return the sequence assigned at write time, never at capture time."""
        async with asyncio.timeout(0.5), self._lock:
            if (kind == wire.START) == self._ready:
                raise wire.ProtocolError
            if kind != wire.STOP and (
                not self._allowed() or asyncio.get_running_loop().time() >= self._deadline
            ):
                raise ConnectionAbortedError
            seq = self._seq + 1
            self._writer.write(wire.encode(kind, self.sid, seq, body))
            self._seq = seq
            if kind in (wire.STILL, wire.FRAME):
                self._image_sent = True
            await self._writer.drain()
            return seq

    async def _heartbeat(self) -> None:
        loop = asyncio.get_running_loop()
        due = self._ready_at + 0.5
        while True:
            await asyncio.sleep(due - loop.time())
            await self.send(wire.PING)
            due += 0.5

    async def monitor(self) -> None:
        """End on startup timeout, disconnect, unexpected packet or fixed expiry."""
        async with asyncio.TaskGroup() as group:
            group.create_task(self._heartbeat())
            async with asyncio.timeout_at(self._deadline):
                await wire.read(self._reader, self.sid, 2, wire.FIRST)
                now = asyncio.get_running_loop().time()
                if not self._image_sent or now >= self._deadline:
                    raise wire.ProtocolError
                self._deadline = now + 15
            async with asyncio.timeout_at(self._deadline):
                if await self._reader.read(1):
                    raise wire.ProtocolError
                raise ConnectionResetError

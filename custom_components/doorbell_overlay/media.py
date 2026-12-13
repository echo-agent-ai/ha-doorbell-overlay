"""Short-lived Protect capture. No camera source or image leaves this pipeline raw."""

import asyncio
from collections.abc import Iterator
from contextlib import closing
from io import BytesIO
from ipaddress import ip_address
import logging
import threading
import time
from urllib.parse import urlsplit

import av
from homeassistant.components import camera
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from PIL import Image

from .wire import MAX_JPEG

_LOGGER = logging.getLogger(__name__)
_INTERVAL = 1 / 6


class Camera:
    """Resolve the configured cameras once for this ring."""

    def __init__(self, hass: HomeAssistant, config) -> None:
        self._hass = hass
        self._config = config

    def _protect(self, key: str) -> str:
        entity_id = self._config[key]
        entry = er.async_get(self._hass).async_get(entity_id)
        if not entry or entry.platform != "unifiprotect":
            raise ValueError
        return entity_id

    async def snapshot(self) -> bytes:
        image = await camera.async_get_image(self._hass, self._protect("still_entity"), timeout=3)
        return image.content

    async def source(self) -> str:
        source = await camera.async_get_stream_source(self._hass, self._protect("live_entity"))
        if not source:
            raise ValueError
        url = urlsplit(source)
        if url.scheme != "rtsps" or not url.hostname:
            raise ValueError
        address = ip_address(url.hostname)
        if not address.is_private or address.is_loopback or address.is_unspecified:
            raise ValueError
        return source

    def packets(self, source: str, stop: threading.Event) -> Iterator[av.Packet]:
        # Only the selected Protect console uses self-signed RTSPS. Never reuse
        # these options for the separate, pinned TV connection.
        options = {
            "rtsp_transport": "tcp", "allowed_media_types": "video",
            "tls_verify": "0", "timeout": "1000000",
        }
        with av.open(source, format="rtsp", options=options, timeout=(2, 1)) as stream:
            for packet in stream.demux(video=0):
                if stop.is_set():
                    return
                yield packet


def _size(width: int, height: int) -> tuple[int, int]:
    if not (0 < width <= 8192 and 0 < height <= 8192 and width * height <= 16_777_216):
        raise ValueError
    ratio = min(1, 640 / width, 1280 / height)
    return max(1, round(width * ratio)), max(1, round(height * ratio))


def _encode(image: Image.Image) -> bytes:
    image.info.clear()
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=80)
    if buf.tell() > MAX_JPEG:
        raise ValueError
    return buf.getvalue()


def _still(data: bytes) -> bytes:
    with Image.open(BytesIO(data), formats=["JPEG"]) as image:
        size = _size(*image.size)
        image.draft("RGB", size)
        return _encode(image.convert("RGB").resize(size))


class Capture:
    """Ring-local media and a one-slot, coalescing worker-to-loop handoff."""

    def __init__(self, devices: Camera) -> None:
        self._devices = devices
        self._loop = asyncio.get_running_loop()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._latest: tuple[float, bytes] | None = None
        self._changed = asyncio.Event()
        self._ended = False

    async def still(self) -> bytes | None:
        try:
            async with asyncio.timeout(3):
                data = await self._devices.snapshot()
            future = self._loop.run_in_executor(None, _still, data)
            try:
                return await asyncio.shield(future)
            finally:
                await future
        except Exception:
            _LOGGER.debug("Snapshot unavailable")
            return None

    async def live(self) -> None:
        try:
            async with asyncio.timeout(2):
                source = await self._devices.source()
            future = self._loop.run_in_executor(None, self._decode, source)
            try:
                await asyncio.shield(future)
            finally:
                self._stop.set()
                await future
        except Exception:
            # Library exceptions and FFmpeg logs may contain credentials.
            _LOGGER.debug("Live source unavailable")
        finally:
            self._ended = True
            self._changed.set()

    def _decode(self, source: str) -> None:
        due = 0.0
        with av.logging.Capture(), closing(self._devices.packets(source, self._stop)) as packets:
            for packet in packets:
                if self._stop.is_set():
                    return
                for frame in packet.decode():
                    now = time.monotonic()
                    if self._stop.is_set():
                        return
                    if now < due - 0.005:
                        continue
                    due = (now if now - due > _INTERVAL else due) + _INTERVAL
                    width, height = _size(frame.width, frame.height)
                    data = _encode(frame.to_image(width=width, height=height))
                    with self._lock:
                        wake = self._latest is None
                        self._latest = now, data
                    if wake:
                        self._loop.call_soon_threadsafe(self._changed.set)

    async def next_frame(self) -> bytes | None:
        """None is terminal EOF/failure; silence alone is a recoverable stall."""
        while True:
            self._changed.clear()
            with self._lock:
                latest, self._latest = self._latest, None
            if latest and time.monotonic() - latest[0] < 0.5:
                return latest[1]
            if self._ended:
                return None
            await self._changed.wait()

"""Admit a fresh Protect event at most once and own its complete lifetime."""

import asyncio
from collections import deque
from datetime import UTC, datetime
import logging

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event

from . import wire
from .media import Camera, Capture
from .transport import Link

_LOGGER = logging.getLogger(__name__)


class Coordinator:
    def __init__(self, hass: HomeAssistant, config) -> None:
        self._hass = hass
        self._config = config
        self._setup = datetime.now(UTC)
        self._seen: deque[str] = deque(maxlen=512)
        self._current: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._unsubscribe = async_track_state_change_event(
            hass, config["power_entity"], self._power_changed
        )

    @callback
    def _power_changed(self, event) -> None:
        state = event.data["new_state"]
        if not state or state.state != "on" or state.attributes.get("restored"):
            self._retire()

    def _retire(self) -> None:
        if self._current is not None:
            self._current.cancel()
            self._current = None

    def _powered(self, stamp: datetime) -> bool:
        state = self._hass.states.get(self._config["power_entity"])
        return bool(
            state and state.state == "on" and not state.attributes.get("restored")
            and state.last_changed <= stamp
        )

    def _admit(self, event_id: str) -> tuple[datetime, float] | str:
        state = self._hass.states.get(self._config["event_entity"])
        if (
            not self._unsubscribe or not state or not event_id
            or state.attributes.get("event_id") != event_id
            or state.attributes.get("event_type") != "ring"
            or state.attributes.get("restored")
        ):
            return "invalid"
        if event_id in self._seen:
            return "duplicate"
        self._seen.append(event_id)
        try:
            stamp = datetime.fromisoformat(state.state)
        except ValueError:
            return "invalid"
        now = self._hass.loop.time()
        if not stamp.tzinfo or stamp <= self._setup:
            return "stale"
        age = (datetime.now(UTC) - stamp).total_seconds()
        if not 0 <= age < 3:
            return "stale"
        if not self._powered(stamp):
            return "power"
        return stamp, now + 3 - age

    async def show(self, event_id: str) -> None:
        """Check and dispatch atomically; automation cancellation cannot queue a replay."""
        result = self._admit(event_id)
        if isinstance(result, str):
            _LOGGER.debug("Ring refused: %s", result)
            return
        self._retire()
        task = self._hass.async_create_background_task(
            self._run(Camera(self._hass, self._config), *result),
            "doorbell_overlay session", eager_start=False,
        )
        self._current = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, devices: Camera, stamp: datetime, deadline: float) -> None:
        task = asyncio.current_task()

        def allowed() -> bool:
            return task is self._current and self._powered(stamp)

        if not allowed():
            return
        config = self._config
        link = Link(
            config["host"], config["port"], config["pin"],
            bytes.fromhex(config["secret"]), deadline, allowed,
        )
        capture = Capture(devices)
        start = self._hass.loop.time()
        try:
            async with asyncio.TaskGroup() as producers:
                still = producers.create_task(capture.still())
                producers.create_task(capture.live())
                async with link:
                    async with asyncio.TaskGroup() as session:
                        session.create_task(link.monitor())
                        session.create_task(_send_still(link, still))
                        session.create_task(_send_video(link, capture))
        except* (OSError, EOFError):
            _LOGGER.debug("Receiver session ended or unavailable")
        finally:
            if self._current is task:
                self._current = None
            _LOGGER.debug("Session cleanup after %.3f s", self._hass.loop.time() - start)

    async def idle(self) -> None:
        """Wait for all retired workers and sockets as well as the current one."""
        while self._tasks:
            await asyncio.wait(self._tasks)

    async def close(self) -> None:
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None
        self._retire()
        await self.idle()


async def _send_still(link: Link, still: asyncio.Task) -> None:
    if data := await asyncio.shield(still):
        await link.send(wire.STILL, data)


async def _send_video(link: Link, capture: Capture) -> None:
    while data := await capture.next_frame():
        await link.send(wire.FRAME, data)
    await link.send(wire.LIVE_END)

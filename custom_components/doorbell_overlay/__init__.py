"""Silent doorbell overlays for a paired local TV."""

import probatio

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from .coordinator import Coordinator

DOMAIN = "doorbell_overlay"
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
type OverlayEntry = ConfigEntry[Coordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Allow HA automations and administrators to present only the current ring."""
    async def show(call: ServiceCall) -> None:
        if entries := hass.config_entries.async_loaded_entries(DOMAIN):
            await entries[0].runtime_data.show(call.data["event_id"])

    async_register_admin_service(
        hass, DOMAIN, "show", show,
        schema=probatio.Schema({probatio.Required("event_id"): str}, extra=probatio.PREVENT_EXTRA),
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: OverlayEntry) -> bool:
    """Own state listeners and outstanding media work for this entry only."""
    coordinator = entry.runtime_data = Coordinator(hass, entry.data)

    async def stop(_event) -> None:
        await coordinator.close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OverlayEntry) -> bool:
    await entry.runtime_data.close()
    return True

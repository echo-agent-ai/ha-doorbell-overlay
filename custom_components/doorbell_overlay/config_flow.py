"""Pair one LAN receiver after explicitly comparing the complete fingerprint."""

from ipaddress import ip_address
import re
from textwrap import wrap
from typing import Any

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers import config_validation as cv, entity_registry as er, selector

from . import DOMAIN, transport

_ENTITY_DOMAINS = {
    "event_entity": "event",
    "power_entity": "remote",
    "still_entity": "camera",
    "live_entity": "camera",
}


def _selector(domain: str) -> selector.EntitySelector:
    filters = {"domain": domain}
    if domain != "remote":
        filters["integration"] = "unifiprotect"
    if domain == "event":
        filters["device_class"] = "doorbell"
    return selector.EntitySelector({"filter": filters})


_USER = probatio.Schema({
    probatio.Required("host"): str,
    probatio.Required("port", default=38765): cv.port,
    **{
        probatio.Required(key): _selector(domain)
        for key, domain in _ENTITY_DOMAINS.items()
    },
})
_CONFIRM = probatio.Schema({
    probatio.Required("confirm_pin", default=False): selector.BooleanSelector(),
    probatio.Required(probatio.Secret("code")): selector.TextSelector({"type": "password"}),
})


class OverlayConfigFlow(ConfigFlow, domain=DOMAIN):
    """Never send a pairing code on a probe or to a changed certificate."""

    VERSION = 1
    _data: dict[str, Any]

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            registry = er.async_get(self.hass)
            for key, domain in _ENTITY_DOMAINS.items():
                entity_id = user_input[key]
                entry = registry.async_get(entity_id)
                if (
                    not entity_id.startswith(domain + ".")
                    or (key != "power_entity" and (not entry or entry.platform != "unifiprotect"))
                ):
                    errors[key] = "invalid_entity"
            try:
                address = ip_address(user_input["host"])
                if not address.is_private or address.is_unspecified or address.is_multicast:
                    errors["host"] = "invalid_host"
            except ValueError:
                errors["host"] = "invalid_host"
            if not errors:
                try:
                    pin = await transport.probe(user_input["host"], user_input["port"])
                except OSError:
                    errors["base"] = "cannot_connect"
                else:
                    self._data = {**user_input, "pin": pin}
                    return await self.async_step_confirm()
        return self.async_show_form(step_id="user", data_schema=_USER, errors=errors)

    async def async_step_confirm(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        pin = self._data["pin"]
        if user_input is not None:
            if user_input["confirm_pin"] is not True:
                errors["confirm_pin"] = "compare_pin"
            elif not re.fullmatch(r"[0-9]{6}", user_input["code"]):
                errors["code"] = "invalid_code"
            else:
                try:
                    secret = await transport.pair(
                        self._data["host"], self._data["port"], pin, user_input["code"]
                    )
                except transport.PinMismatch:
                    return self.async_abort(reason="pin_changed")
                except (OSError, EOFError):
                    errors["base"] = "pair_failed"
                else:
                    return self.async_create_entry(
                        title="Doorbell Overlay", data={**self._data, "secret": secret.hex()}
                    )
        return self.async_show_form(
            step_id="confirm", data_schema=_CONFIRM, errors=errors,
            description_placeholders={"fingerprint": " ".join(wrap(pin, 4))},
        )

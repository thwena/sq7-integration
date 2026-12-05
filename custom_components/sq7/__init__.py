"""Home Assistant setup for the SQ7 integration."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .coordinator import Sq7Coordinator

PLATFORMS = (Platform.BUTTON,)


def _async_register_services(hass: HomeAssistant) -> None:
    """Register integration-wide automation actions once an entry is loaded."""
    if hass.services.has_service(DOMAIN, "refresh_channels"):
        return

    hass.data.setdefault(DOMAIN, {})

    async def get_coordinator(call: ServiceCall) -> Sq7Coordinator:
        device = dr.async_get(hass).async_get(call.data["device_id"])
        if device is None:
            raise HomeAssistantError("The selected SQ device is not registered")
        entry_id = next(
            (
                identifier
                for domain, identifier in device.identifiers
                if domain == DOMAIN
            ),
            None,
        )
        coordinator = hass.data[DOMAIN].get(entry_id)
        if coordinator is None:
            raise HomeAssistantError("The selected SQ integration is not loaded")
        return coordinator

    async def refresh_service(call: ServiceCall) -> None:
        coordinator = await get_coordinator(call)
        await coordinator.async_refresh_channels()

    async def unmute_service(call: ServiceCall) -> None:
        coordinator = await get_coordinator(call)
        await coordinator.async_unmute_channel_by_name(call.data["channel_name"])

    hass.services.async_register(
        DOMAIN,
        "refresh_channels",
        refresh_service,
        schema=vol.Schema({vol.Required("device_id"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        "unmute_channel_by_name",
        unmute_service,
        schema=vol.Schema(
            {
                vol.Required("device_id"): cv.string,
                vol.Required("channel_name"): cv.string,
            }
        ),
    )
async def async_setup_entry(hass: HomeAssistant, entry) -> bool:
    """Set up an SQ7 entry."""
    _async_register_services(hass)
    coordinator = Sq7Coordinator(
        hass,
        entry.entry_id,
        entry.data[CONF_HOST],
        int(entry.options.get("midi_channel", entry.data.get("midi_channel", 1))),
        entry.data.get("name", entry.title),
    )
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    coordinator.start()
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_options_updated(hass: HomeAssistant, entry) -> None:
    """Reload the entry after option changes."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry) -> bool:
    """Unload an SQ7 entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: Sq7Coordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_shutdown()
        if not hass.data[DOMAIN]:
            hass.services.async_remove(DOMAIN, "refresh_channels")
            hass.services.async_remove(DOMAIN, "unmute_channel_by_name")
    return unload_ok

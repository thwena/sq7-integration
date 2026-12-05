"""Home Assistant actions for SQ7 controls."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .coordinator import Sq7Coordinator
from .protocol import MUTE_CHANNEL_TYPES


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register SQ7 actions during integration setup."""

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
        coordinator = hass.data.get(DOMAIN, {}).get(entry_id)
        if coordinator is None:
            raise HomeAssistantError("The selected SQ integration is not loaded")
        return coordinator

    async def refresh_channels(call: ServiceCall) -> None:
        coordinator = await get_coordinator(call)
        await coordinator.async_refresh_channels()

    async def list_channels(call: ServiceCall) -> ServiceResponse:
        coordinator = await get_coordinator(call)
        await coordinator.async_refresh_channels()
        return {
            "channels": [
                {
                    "type": channel["type"],
                    "number": channel["number"],
                    "name": channel["name"],
                    "b3_address": f"0x{channel['b3_address']:02X}",
                    "mapping_confirmed": channel["mapping_confirmed"],
                }
                for channel in coordinator.channels
            ]
        }

    async def unmute_channel_by_name(call: ServiceCall) -> None:
        coordinator = await get_coordinator(call)
        await coordinator.async_unmute_channel_by_name(call.data["channel_name"])

    async def mute_channel_by_name(call: ServiceCall) -> None:
        coordinator = await get_coordinator(call)
        await coordinator.async_mute_channel_by_name(call.data["channel_name"])

    async def unmute_channel_by_number(call: ServiceCall) -> None:
        coordinator = await get_coordinator(call)
        await coordinator.async_set_channel_mute_by_number(
            call.data["channel_type"], call.data["channel_number"], muted=False
        )

    async def mute_channel_by_number(call: ServiceCall) -> None:
        coordinator = await get_coordinator(call)
        await coordinator.async_set_channel_mute_by_number(
            call.data["channel_type"], call.data["channel_number"], muted=True
        )

    hass.services.async_register(
        DOMAIN,
        "refresh_channels",
        refresh_channels,
        schema=vol.Schema({vol.Required("device_id"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        "list_channels",
        list_channels,
        schema=vol.Schema({vol.Required("device_id"): cv.string}),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "mute_channel_by_name",
        mute_channel_by_name,
        schema=vol.Schema(
            {
                vol.Required("device_id"): cv.string,
                vol.Required("channel_name"): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "mute_channel_by_number",
        mute_channel_by_number,
        schema=vol.Schema(
            {
                vol.Required("device_id"): cv.string,
                vol.Required("channel_type"): vol.In(tuple(MUTE_CHANNEL_TYPES)),
                vol.Required("channel_number"): cv.positive_int,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "unmute_channel_by_number",
        unmute_channel_by_number,
        schema=vol.Schema(
            {
                vol.Required("device_id"): cv.string,
                vol.Required("channel_type"): vol.In(tuple(MUTE_CHANNEL_TYPES)),
                vol.Required("channel_number"): cv.positive_int,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "unmute_channel_by_name",
        unmute_channel_by_name,
        schema=vol.Schema(
            {
                vol.Required("device_id"): cv.string,
                vol.Required("channel_name"): cv.string,
            }
        ),
    )

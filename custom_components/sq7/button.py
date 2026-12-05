"""Refresh control for the SQ7 integration."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import Sq7Coordinator


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Set up the refresh button."""
    coordinator: Sq7Coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([Sq7RefreshButton(coordinator, entry.entry_id)])


class Sq7RefreshButton(CoordinatorEntity[Sq7Coordinator], ButtonEntity):
    """Refresh channel labels from the mixer on demand."""

    _attr_has_entity_name = True
    _attr_name = "Refresh channels"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator: Sq7Coordinator, entry_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_refresh_channels"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=self.coordinator.title,
            manufacturer="Allen & Heath",
            model="SQ7",
        )

    @property
    def available(self) -> bool:
        """Allow pressing to reconnect even when the mixer is currently offline."""
        return True

    async def async_press(self) -> None:
        """Reconnect and wait until a new channel snapshot is loaded."""
        try:
            await self.coordinator.async_refresh_channels()
        except Exception as err:
            raise HomeAssistantError(f"SQ channel refresh failed: {err}") from err

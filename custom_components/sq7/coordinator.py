"""Connection manager and name-based controls for an SQ mixer."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, NAME_REFRESH_MAX_AGE_SECONDS, RECONNECT_DELAY_SECONDS
from .protocol import (
    async_open_and_read_inputs,
    async_set_channel_mute_by_number as send_channel_mute_by_number,
    async_set_input_mute,
)

_LOGGER = logging.getLogger(__name__)


class Sq7Coordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Keep an SQ connection alive, cache its input labels, and reconnect."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        host: str,
        midi_channel: int,
        title: str,
    ) -> None:
        super().__init__(hass, _LOGGER, name=title, update_interval=None)
        self.entry_id = entry_id
        self.host = host
        self.midi_channel = midi_channel
        self.title = title
        self.online = False
        self.channels: list[dict[str, Any]] = []
        self.refreshed_at: datetime | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._reader: asyncio.StreamReader | None = None
        self._udp_transport: asyncio.DatagramTransport | None = None
        self._listener_task: asyncio.Task | None = None
        self._keepalive_task: asyncio.Task | None = None
        self._manager_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._disconnected = asyncio.Event()
        self._stopping = False
        self._generation = 0

    @property
    def device_identifier(self) -> tuple[str, str]:
        """Return the registry identifier for this mixer."""
        return DOMAIN, self.entry_id

    def start(self) -> None:
        """Start the automatic connect/reconnect loop."""
        if self._manager_task is None:
            self._manager_task = self.hass.async_create_task(self._connection_manager())

    async def _connection_manager(self) -> None:
        """Reconnect after boot or whenever the mixer drops its connection."""
        while not self._stopping:
            self._disconnected.clear()
            if self.online:
                await self._disconnected.wait()
                continue
            try:
                await self.async_refresh_channels()
            except (UpdateFailed, HomeAssistantError):
                await asyncio.sleep(RECONNECT_DELAY_SECONDS)

    async def async_refresh_channels(self) -> None:
        """Force a fresh mixer connection and replace the channel snapshot."""
        async with self._lock:
            await self._close_connection()
            try:
                channels, reader, writer, udp_transport = await async_open_and_read_inputs(
                    self.host,
                    timezone_name=self.hass.config.time_zone,
                )
            except Exception as err:
                self.online = False
                self._disconnected.set()
                self.async_set_updated_data(
                    {
                        "channels": self.channels,
                        "refreshed_at": self.refreshed_at,
                        "connected": False,
                    }
                )
                raise UpdateFailed(f"Could not refresh channels from {self.host}: {err}") from err

            self.channels = channels
            self.refreshed_at = datetime.now(UTC)
            self._reader = reader
            self._writer = writer
            self._udp_transport = udp_transport
            self.online = True
            self._generation += 1
            generation = self._generation
            self._disconnected.clear()
            self.async_set_updated_data(
                {
                    "channels": self.channels,
                    "refreshed_at": self.refreshed_at,
                    "connected": True,
                }
            )
            self._listener_task = self.hass.async_create_task(
                self._listen_for_disconnect(reader, generation)
            )
            self._keepalive_task = self.hass.async_create_task(
                self._keepalive(writer, generation)
            )
            _LOGGER.info(
                "Connected to %s and refreshed %d SQ input labels",
                self.host,
                len(channels),
            )

    async def _listen_for_disconnect(
        self,
        reader: asyncio.StreamReader,
        generation: int,
    ) -> None:
        """Read mixer frames so TCP closure is detected promptly."""
        try:
            while not self._stopping and generation == self._generation:
                marker = await reader.readexactly(1)
                if not marker:
                    raise ConnectionError("SQ closed the TCP connection")
                if marker == b"\xF7":
                    await reader.readexactly(7)
                    continue
                if marker != b"\x7F":
                    raise ConnectionError(f"Unexpected SQ marker {marker!r}")
                header = await reader.readexactly(5)
                subtype = header[0]
                size = int.from_bytes(header[1:], "little")
                if size > 2 * 1024 * 1024:
                    raise ConnectionError(f"Unexpected SQ frame size {size}")
                payload = await reader.readexactly(size)
                if subtype == 0x04 and len(payload) >= 97376:
                    # A full state broadcast can follow a scene recall. Keep the
                    # cached labels synchronized if the mixer sends one.
                    self.channels = self._parse_snapshot(payload)
                    self.refreshed_at = datetime.now(UTC)
                    self.async_set_updated_data(
                        {
                            "channels": self.channels,
                            "refreshed_at": self.refreshed_at,
                            "connected": True,
                        }
                    )
        except asyncio.CancelledError:
            raise
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as err:
            if generation == self._generation and not self._stopping:
                _LOGGER.warning("SQ connection to %s was lost: %s", self.host, err)
                self.online = False
                self.async_set_updated_data(
                    {
                        "channels": self.channels,
                        "refreshed_at": self.refreshed_at,
                        "connected": False,
                    }
                )
                self._disconnected.set()

    @staticmethod
    def _parse_snapshot(payload: bytes) -> list[dict[str, Any]]:
        """Parse names from a full parameter-state frame."""
        channels = []
        for b3 in range(48):
            offset = 884 + b3 * 336
            raw = payload[offset : offset + 16]
            name = raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
            channels.append({"number": b3 + 1, "name": name})
        return channels

    async def _keepalive(
        self,
        writer: asyncio.StreamWriter,
        generation: int,
    ) -> None:
        """Keep the SQ control connection active."""
        try:
            while not self._stopping and generation == self._generation:
                writer.write(b"\x7f\x03\x00\x00\x00\x00")
                await writer.drain()
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError) as err:
            _LOGGER.debug("SQ keepalive failed for %s: %s", self.host, err)
            if generation == self._generation:
                self.online = False
                self._disconnected.set()

    async def _close_connection(self) -> None:
        """Close connection tasks and their transports."""
        current = asyncio.current_task()
        for task in (self._listener_task, self._keepalive_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._listener_task = None
        self._keepalive_task = None
        if self._writer is not None:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except (ConnectionError, OSError):
                pass
        self._writer = None
        self._reader = None
        if self._udp_transport is not None:
            self._udp_transport.close()
            self._udp_transport = None
        self.online = False

    async def async_unmute_channel_by_name(self, requested_name: str) -> None:
        """Resolve one exact label and send MIDI unmute."""
        await self.async_set_channel_mute_by_name(requested_name, muted=False)

    async def async_mute_channel_by_name(self, requested_name: str) -> None:
        """Resolve one exact label and send MIDI mute."""
        await self.async_set_channel_mute_by_name(requested_name, muted=True)

    async def async_set_channel_mute_by_number(
        self, channel_type: str, channel_number: int, *, muted: bool
    ) -> None:
        """Set mute by explicit channel type and one-based channel number."""
        action = "mute" if muted else "unmute"
        try:
            await send_channel_mute_by_number(
                self.host,
                channel_type,
                channel_number,
                self.midi_channel,
                muted,
            )
        except Exception as err:
            raise HomeAssistantError(
                f"Could not {action} SQ {channel_type} {channel_number}: {err}"
            ) from err
        _LOGGER.info(
            "Set SQ %s %d mute to %s", channel_type, channel_number, muted
        )

    async def async_set_channel_mute_by_name(
        self, requested_name: str, *, muted: bool
    ) -> None:
        """Refresh if needed, resolve one exact label, then set its mute state."""
        name = requested_name.strip()
        if not name:
            raise HomeAssistantError("A channel name is required")

        is_fresh = (
            self.refreshed_at is not None
            and datetime.now(UTC) - self.refreshed_at
            <= timedelta(seconds=NAME_REFRESH_MAX_AGE_SECONDS)
        )
        if not self.online or not is_fresh:
            await self.async_refresh_channels()

        matches = [
            channel
            for channel in self.channels
            if channel["name"].strip().casefold() == name.casefold()
        ]
        if not matches:
            raise HomeAssistantError(f"No SQ input channel named {name!r} was found")
        if len(matches) != 1:
            numbers = ", ".join(str(channel["number"]) for channel in matches)
            raise HomeAssistantError(
                f"Channel name {name!r} is ambiguous; it matches inputs {numbers}"
            )

        channel_number = matches[0]["number"]
        action = "mute" if muted else "unmute"
        try:
            await async_set_input_mute(
                self.host, channel_number, self.midi_channel, muted
            )
        except Exception as err:
            raise HomeAssistantError(
                f"Could not {action} SQ input {channel_number} ({name}): {err}"
            ) from err
        _LOGGER.info("Set SQ input %d (%r) mute to %s", channel_number, name, muted)

    async def async_shutdown(self) -> None:
        """Stop background tasks and close network transports."""
        self._stopping = True
        self._disconnected.set()
        if self._manager_task is not None:
            self._manager_task.cancel()
            try:
                await self._manager_task
            except asyncio.CancelledError:
                pass
            self._manager_task = None
        async with self._lock:
            await self._close_connection()

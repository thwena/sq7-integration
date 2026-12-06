"""Direct SQ channel-name discovery and MIDI-over-TCP mute commands.

The channel-name transport follows public, community reverse-engineered SQ protocol
research. The mute message itself follows the published SQ MIDI NRPN protocol.
"""

from __future__ import annotations

import asyncio
import logging
import struct
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

_LOGGER = logging.getLogger(__name__)

SQ_CONTROL_PORT = 51326
SQ_MIDI_PORT = 51325
PARAM_DATA_SIZE = 97376
INPUT_COUNT = 48
MAX_FRAME_SIZE = 2 * 1024 * 1024
MUTE_CHANNEL_TYPES = {
    "input": (0x00, 0x00, 48),
    "group": (0x00, 0x30, 12),
    "fx_return": (0x00, 0x3C, 8),
    "lr": (0x00, 0x44, 1),
    "aux": (0x00, 0x45, 12),
    "fx_send": (0x00, 0x51, 4),
    "matrix": (0x00, 0x55, 3),
    "dca": (0x02, 0x00, 8),
    "mute_group": (0x04, 0x00, 8),
}


# Request the full SQ parameter stream with the documented all-parameters mask.
_SQ_PARAMETER_SUBSCRIPTION = bytes([0xFF]) * 8192


class _UdpSink(asyncio.DatagramProtocol):
    """Receive and discard mixer meter datagrams used by the SQ handshake."""

    def __init__(self) -> None:
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: Any) -> None:
        return


def _frame(subtype: int, payload: bytes = b"") -> bytes:
    """Encode an SQ length-prefixed control frame."""
    return b"\x7f" + bytes((subtype,)) + struct.pack("<I", len(payload)) + payload


async def _read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    """Read one framed SQ message from a TCP byte stream."""
    marker = (await reader.readexactly(1))[0]
    if marker == 0xF7:
        return marker, await reader.readexactly(7)
    if marker != 0x7F:
        raise ValueError(f"Unexpected SQ frame marker 0x{marker:02x}")

    header = await reader.readexactly(5)
    subtype = header[0]
    size = struct.unpack("<I", header[1:])[0]
    if size > MAX_FRAME_SIZE:
        raise ValueError(f"SQ frame is too large ({size} bytes)")
    return subtype, await reader.readexactly(size)


async def _read_subtype(
    reader: asyncio.StreamReader,
    expected: int,
    timeout: float,
) -> bytes:
    """Read until a particular SQ frame subtype arrives."""
    async with asyncio.timeout(timeout):
        while True:
            subtype, payload = await _read_frame(reader)
            if subtype == expected:
                return payload


def parse_channel_names(payload: bytes) -> list[dict[str, Any]]:
    """Parse known named slots and report other named snapshot slots by B3 address."""
    if len(payload) < PARAM_DATA_SIZE:
        raise ValueError(
            f"Incomplete SQ parameter snapshot: {len(payload)} of "
            f"{PARAM_DATA_SIZE} bytes"
        )

    known_slots: dict[int, tuple[str, int, bool]] = {
        **{index: ("input", index + 1, True) for index in range(48)},
        **{0x30 + index: ("stereo_input", index + 1, True) for index in range(3)},
        **{0x37 + index: ("dca_candidate", index + 1, False) for index in range(8)},
        **{0x40 + index: ("fx_return", index + 1, True) for index in range(4)},
        **{0x58 + index: ("mix_bus", index + 1, True) for index in range(12)},
        0x68: ("lr", 1, True),
    }

    channels = []
    for b3 in range(128):
        offset = 884 + b3 * 336
        raw = payload[offset : offset + 16]
        raw_name = raw.split(b"\x00", 1)[0]
        # Unused snapshot slots can contain binary bytes. Replacement decoding
        # turns those into printable � characters, which look like channel
        # names and leak into the list (for example the tail slot at 0x7F).
        try:
            name = raw_name.decode("ascii").strip()
        except UnicodeDecodeError:
            continue
        if not name or not name.isprintable():
            if b3 < INPUT_COUNT:
                channel_type, number, confirmed = known_slots[b3]
                channels.append(
                    {
                        "type": channel_type,
                        "number": number,
                        "name": "",
                        "b3_address": b3,
                        "mapping_confirmed": confirmed,
                    }
                )
            continue
        channel_type, number, confirmed = known_slots.get(
            b3, ("unknown", 0, False)
        )
        channels.append(
            {
                "type": channel_type,
                "number": number or None,
                "name": name,
                "b3_address": b3,
                "mapping_confirmed": confirmed,
            }
        )
    return channels


async def async_open_and_read_channels(
    host: str,
    port: int = SQ_CONTROL_PORT,
    timeout: float = 12.0,
    timezone_name: str = "UTC",
) -> tuple[list[dict[str, Any]], asyncio.StreamReader, asyncio.StreamWriter, asyncio.DatagramTransport]:
    """Connect to the SQ, perform its handshake, and return named channel slots.

    The TCP connection is returned open so the caller can keep it alive and detect
    a mixer reboot. The caller owns and must close the TCP and UDP transports.
    """
    loop = asyncio.get_running_loop()
    udp_transport, _ = await loop.create_datagram_endpoint(
        _UdpSink,
        local_addr=("0.0.0.0", 0),
    )
    udp_port = udp_transport.get_extra_info("sockname")[1]
    writer: asyncio.StreamWriter | None = None
    phase = "opening TCP control connection"
    mixer_firmware: str | None = None

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout,
        )

        async with asyncio.timeout(timeout):
            # Follow the startup sequence from the successful Mixing Station
            # capture: ACK → version → type negotiation → UDP registration →
            # initial scene blocks → state ACK → parameter subscription.
            phase = "sending the initial acknowledgement (frame 0x01)"
            writer.write(_frame(0x01))
            await writer.drain()
            phase = "waiting for mixer version (frame 0x02)"
            version_payload = await _read_subtype(reader, 0x02, timeout)
            if len(version_payload) >= 3:
                mixer_firmware = f"{version_payload[1]}.{version_payload[2]}"
                if len(version_payload) >= 6:
                    build = int.from_bytes(version_payload[4:6], "little")
                    mixer_firmware = f"{mixer_firmware} build {build}"
            phase = "requesting mixer type (frame 0x0b)"
            writer.write(_frame(0x0B, b"\x02\x00"))
            await writer.drain()
            phase = "waiting for mixer-type response (frame 0x0c)"
            await _read_subtype(reader, 0x0C, timeout)

            phase = "registering the UDP meter endpoint"
            writer.write(_frame(0x00, struct.pack("<H", udp_port)))
            await writer.drain()
            phase = "waiting for the meter-port response (frame 0x00)"
            await _read_subtype(reader, 0x00, timeout)

            # Mixing Station receives two short scene-info blocks before it
            # acknowledges state and subscribes to the parameter stream.
            phase = "waiting for initial scene information (frame 0x08)"
            await _read_subtype(reader, 0x08, timeout)
            await _read_subtype(reader, 0x08, timeout)
            await asyncio.sleep(0.2)

            phase = "acknowledging initial state (frame 0x14)"
            writer.write(_frame(0x14))
            await writer.drain()
            phase = "subscribing to SQ parameters (frame 0x0a)"
            writer.write(_frame(0x0A, _SQ_PARAMETER_SUBSCRIPTION))
            await writer.drain()

            await asyncio.sleep(0.002)
            writer.write(_frame(0x03))
            await writer.drain()

            # These DSP reads, followed by the timestamp frame, precede the full
            # 0x04 parameter snapshot in the successful Mixing Station capture.
            init_reads = (
                bytes((0xF7, 0x02, 0x02, 0x20, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x04, 0x04, 0x27, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x04, 0x04, 0x29, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x04, 0x04, 0x25, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x02, 0x02, 0x24, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x1D, 0x1D, 0x20, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x1E, 0x1E, 0x20, 0x00, 0x00, 0x00, 0x00)),
            )
            for index, read in enumerate(init_reads):
                await asyncio.sleep(0.002 if index < 2 else 0.04)
                phase = "sending the Mixing Station initialization DSP reads"
                writer.write(read)
                await writer.drain()

            current_time = datetime.now(ZoneInfo(timezone_name))
            utc_offset = current_time.utcoffset()
            offset_hours = int(utc_offset.total_seconds() / 3600) if utc_offset else 0
            writer.write(
                _frame(0x1A, struct.pack("<ii", int(current_time.timestamp()), offset_hours))
            )
            await writer.drain()

            phase = "waiting for the initial state (frame 0x15)"
            await _read_subtype(reader, 0x15, timeout)

            # The complete parameter dump contains names for mixer channel slots.
            phase = "waiting for the parameter snapshot (frame 0x04)"
            async with asyncio.timeout(timeout):
                while True:
                    subtype, payload = await _read_frame(reader)
                    if subtype == 0x04 and len(payload) >= PARAM_DATA_SIZE:
                        return parse_channel_names(payload), reader, writer, udp_transport
    except BaseException as err:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
        udp_transport.close()
        if isinstance(err, ConnectionResetError):
            firmware_detail = (
                f" (mixer firmware {mixer_firmware})" if mixer_firmware else ""
            )
            raise ConnectionError(
                f"SQ reset the connection while {phase}{firmware_detail}: {err}"
            ) from err
        raise


async def async_set_input_mute(
    host: str,
    channel_number: int,
    midi_channel: int,
    muted: bool,
) -> None:
    """Send an absolute MIDI NRPN mute-on or mute-off command for one SQ input."""
    if not 1 <= channel_number <= INPUT_COUNT:
        raise ValueError(f"Input channel must be between 1 and {INPUT_COUNT}")
    await async_set_mute_parameter(
        host, 0x00, channel_number - 1, midi_channel, muted
    )


async def async_set_channel_mute_by_number(
    host: str,
    channel_type: str,
    channel_number: int,
    midi_channel: int,
    muted: bool,
) -> None:
    """Set a supported SQ channel's mute state by type and one-based number."""
    try:
        parameter_msb, first_parameter_lsb, maximum = MUTE_CHANNEL_TYPES[channel_type]
    except KeyError as err:
        raise ValueError(f"Unsupported SQ mute channel type: {channel_type}") from err
    if not 1 <= channel_number <= maximum:
        raise ValueError(
            f"{channel_type} number must be between 1 and {maximum}"
        )
    await async_set_mute_parameter(
        host,
        parameter_msb,
        first_parameter_lsb + channel_number - 1,
        midi_channel,
        muted,
    )


async def async_set_mute_parameter(
    host: str,
    parameter_msb: int,
    parameter_lsb: int,
    midi_channel: int,
    muted: bool,
) -> None:
    """Send an absolute mute NRPN for the specified documented parameter."""
    if not 1 <= midi_channel <= 16:
        raise ValueError("MIDI channel must be between 1 and 16")
    if not 0 <= parameter_msb <= 0x7F or not 0 <= parameter_lsb <= 0x7F:
        raise ValueError("SQ mute parameter bytes must be between 0 and 127")

    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, SQ_MIDI_PORT),
        timeout=5,
    )
    try:
        # The SQ sends its surface state immediately after connection. Drain it
        # before writing, as required by MIDI-over-TCP clients.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 1.0
        while loop.time() < deadline:
            try:
                await asyncio.wait_for(reader.read(4096), timeout=0.12)
            except TimeoutError:
                break

        status = 0xB0 | (midi_channel - 1)
        mute_value = 0x01 if muted else 0x00
        message = bytes(
            (
                status, 0x63, parameter_msb,  # NRPN parameter MSB
                status, 0x62, parameter_lsb,  # NRPN parameter LSB
                status, 0x06, 0x00,  # Data Entry MSB
                status, 0x26, mute_value,  # Data Entry LSB: mute on/off
            )
        )
        writer.write(message)
        await asyncio.wait_for(writer.drain(), timeout=3)
        await asyncio.sleep(0.05)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionError, OSError):
            pass

"""Direct SQ channel-name discovery and MIDI-over-TCP mute commands.

The channel-name transport follows public, community reverse-engineered SQ protocol
research. The mute message itself follows the published SQ MIDI NRPN protocol.
"""

from __future__ import annotations

import asyncio
import logging
import struct
from typing import Any

_LOGGER = logging.getLogger(__name__)

SQ_CONTROL_PORT = 51326
SQ_MIDI_PORT = 51325
PARAM_DATA_SIZE = 97376
INPUT_COUNT = 48
MAX_FRAME_SIZE = 2 * 1024 * 1024


def _mixpad_subscription_mask() -> bytes:
    """Build the 8 KiB SQ state subscription observed from SQ MixPad.

    The all-0xFF mask used by some protocol examples does not match the SQ7
    MixPad 1.6 startup sequence. This sparse subscription mask is taken from
    the successful SQ7/MixPad capture that returned the full parameter snapshot.
    """
    mask = bytearray(8192)
    for start, end in (
        (0, 160),
        (224, 256),
        (288, 320),
        (352, 864),
        (928, 1088),
        (1120, 1344),
        (1376, 1408),
        (1440, 1472),
        (1504, 1568),
        (1664, 1696),
        (1728, 1760),
    ):
        mask[start:end] = b"\xff" * (end - start)

    # These two bytes are part of the SQ7's captured subscription structure.
    mask[4616] = 0x42
    mask[4632] = 0x42
    return bytes(mask)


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


def _parse_input_names(payload: bytes) -> list[dict[str, Any]]:
    """Parse the 48 input labels from the initial parameter snapshot."""
    if len(payload) < PARAM_DATA_SIZE:
        raise ValueError(
            f"Incomplete SQ parameter snapshot: {len(payload)} of "
            f"{PARAM_DATA_SIZE} bytes"
        )

    channels = []
    for b3 in range(INPUT_COUNT):
        offset = 884 + b3 * 336
        raw = payload[offset : offset + 16]
        name = raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
        channels.append({"number": b3 + 1, "name": name})
    return channels


async def async_open_and_read_inputs(
    host: str,
    port: int = SQ_CONTROL_PORT,
    timeout: float = 12.0,
) -> tuple[list[dict[str, Any]], asyncio.StreamReader, asyncio.StreamWriter, asyncio.DatagramTransport]:
    """Connect to the SQ, perform its handshake, and return live input labels.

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
            # Register the local UDP meter port, then follow the MixPad-compatible
            # TCP handshake: meter response → ACK → version → state ACK → init
            # state → type negotiation → full parameter subscription.
            phase = "registering the UDP meter endpoint"
            writer.write(_frame(0x00, struct.pack("<H", udp_port)))
            await writer.drain()
            phase = "waiting for the meter-port response (frame 0x00)"
            await _read_subtype(reader, 0x00, timeout)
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
            phase = "acknowledging initial state (frame 0x14)"
            writer.write(_frame(0x14))
            await writer.drain()

            phase = "waiting for initial state (frame 0x15)"
            await _read_subtype(reader, 0x15, timeout)
            phase = "requesting mixer type (frame 0x0b)"
            writer.write(_frame(0x0B, b"\x02\x00"))
            await writer.drain()

            phase = "waiting for mixer-type response (frame 0x0c)"
            await _read_subtype(reader, 0x0C, timeout)
            phase = "requesting the parameter snapshot (frame 0x0a)"
            writer.write(_frame(0x0A, _mixpad_subscription_mask()))
            await writer.drain()

            # SQ MixPad sends these subscription frames in sequence.
            for subtype in (0x0D, 0x11, 0x0F):
                await asyncio.sleep(0.04)
                writer.write(_frame(subtype))
                await writer.drain()

            # Replay the initialization DSP reads observed in the successful MixPad
            # capture. The first read requests scene information; the following
            # reads initialize the mixer state and trigger the 0x04 ParamData dump
            # that contains the channel names.
            init_reads = (
                bytes((0xF7, 0x02, 0x02, 0x20, 0xFF, 0xFF, 0xFF, 0xFF)),
                bytes((0xF7, 0x04, 0x04, 0x25, 0xFF, 0xFF, 0xFF, 0xFF)),
                bytes((0xF7, 0x04, 0x04, 0x27, 0xFF, 0xFF, 0xFF, 0xFF)),
                bytes((0xF7, 0x04, 0x04, 0x29, 0xFF, 0xFF, 0xFF, 0xFF)),
                bytes((0xF7, 0x1A, 0x1A, 0x26, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x1A, 0x1A, 0x20, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x1D, 0x1D, 0x20, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x1E, 0x1E, 0x20, 0x00, 0x00, 0x00, 0x00)),
                bytes((0xF7, 0x02, 0x02, 0x24, 0x00, 0x00, 0x00, 0x00)),
            )
            for read in init_reads:
                await asyncio.sleep(0.1)
                phase = "sending the MixPad initialization DSP reads"
                writer.write(read)
                await writer.drain()

            # The complete parameter dump contains the current input labels.
            phase = "waiting for the parameter snapshot after MixPad initialization reads (frame 0x04)"
            async with asyncio.timeout(timeout):
                while True:
                    subtype, payload = await _read_frame(reader)
                    if subtype == 0x04 and len(payload) >= PARAM_DATA_SIZE:
                        return _parse_input_names(payload), reader, writer, udp_transport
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


async def async_unmute_input(
    host: str,
    channel_number: int,
    midi_channel: int,
) -> None:
    """Send an absolute MIDI NRPN mute-off command for one SQ input."""
    if not 1 <= channel_number <= INPUT_COUNT:
        raise ValueError(f"Input channel must be between 1 and {INPUT_COUNT}")
    if not 1 <= midi_channel <= 16:
        raise ValueError("MIDI channel must be between 1 and 16")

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
        parameter_lsb = channel_number - 1
        message = bytes(
            (
                status, 0x63, 0x00,  # NRPN parameter MSB
                status, 0x62, parameter_lsb,  # NRPN parameter LSB
                status, 0x06, 0x00,  # Data Entry MSB
                status, 0x26, 0x00,  # Data Entry LSB: mute off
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

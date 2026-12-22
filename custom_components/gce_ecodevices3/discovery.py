"""Search for EcoDevices 3 on the local network.

The device answers the announce protocol of its Microchip network stack: a
text sent over UDP to port 30303 gets back a few lines describing the device.
Firmware 1.4.0 only answers when the request itself comes from port 30303.

This module does not depend on Home Assistant.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
import re
from typing import Final, override

DISCOVERY_PORT: Final = 30303
DISCOVERY_TIMEOUT: Final = 2.0
BROADCAST_ADDRESS: Final = "255.255.255.255"

_REQUEST: Final = b"Discovery: Who is out there?"
_PRODUCT: Final = "ECODEVICES3"
_MAC_PATTERN: Final = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")
_FIELDS: Final = 4
_MAX_PORT: Final = 65535


class EcoDevices3DiscoveryError(Exception):
    """The search could not be started, usually because the port is in use."""


@dataclass(frozen=True, slots=True)
class DiscoveredDevice:
    """One device that answered the search."""

    host: str
    mac: str
    """MAC address, lower-case, colon-separated."""
    port: int
    """HTTP port of the web interface."""
    host_name: str


def parse_answer(payload: bytes, host: str) -> DiscoveredDevice | None:
    """Return the device described by an answer, ``None`` if it is not an EcoDevices 3."""
    lines = [line.strip() for line in payload.decode("latin-1").splitlines()]
    if len(lines) < _FIELDS:
        return None
    host_name, raw_mac, raw_port, product = lines[:_FIELDS]
    if product.replace(" ", "").upper() != _PRODUCT:
        return None
    mac = raw_mac.replace("-", ":").lower()
    if not _MAC_PATTERN.fullmatch(mac):
        return None
    if not raw_port.isdecimal() or not 0 < int(raw_port) <= _MAX_PORT:
        return None
    return DiscoveredDevice(host=host, mac=mac, port=int(raw_port), host_name=host_name)


class _Collector(asyncio.DatagramProtocol):
    """Gather the answers received on the search socket."""

    def __init__(self) -> None:
        self.devices: dict[str, DiscoveredDevice] = {}

    @override
    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if (device := parse_answer(data, addr[0])) is not None:
            self.devices.setdefault(device.mac, device)


async def async_discover(
    targets: Iterable[str] = (BROADCAST_ADDRESS,),
    *,
    timeout: float = DISCOVERY_TIMEOUT,  # noqa: ASYNC109
    local_port: int = DISCOVERY_PORT,
    remote_port: int = DISCOVERY_PORT,
) -> list[DiscoveredDevice]:
    """Ask every target who is there and return the EcoDevices 3 that answered."""
    loop = asyncio.get_running_loop()
    try:
        # All interfaces: the answers to a broadcast come back on any of them.
        transport, protocol = await loop.create_datagram_endpoint(
            _Collector,
            local_addr=("0.0.0.0", local_port),  # noqa: S104
            allow_broadcast=True,
        )
    except OSError as err:
        raise EcoDevices3DiscoveryError(f"Cannot listen on UDP port {local_port}") from err
    try:
        for target in targets:
            transport.sendto(_REQUEST, (target, remote_port))
        await asyncio.sleep(timeout)
    finally:
        transport.close()
    return list(protocol.devices.values())

"""Tests of the network search, against a fake device on the local machine."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import socket

import pytest

from custom_components.gce_ecodevices3.discovery import (
    DiscoveredDevice,
    EcoDevices3DiscoveryError,
    async_discover,
    parse_answer,
)

pytestmark = pytest.mark.usefixtures("socket_enabled")

ANSWER = b"ECODEVICES3\r\n00-04-A3-00-00-01\r\n80\r\nECODEVICES 3\r\n"
DEVICE = DiscoveredDevice(
    host="127.0.0.1", mac="00:04:a3:00:00:01", port=80, host_name="ECODEVICES3"
)


class FakeAnnouncer(asyncio.DatagramProtocol):
    """Answer every request like a device would."""

    def __init__(self, *answers: bytes) -> None:
        """Remember what to answer."""
        self.answers = answers
        self.requests: list[bytes] = []
        self.transport: asyncio.DatagramTransport | None = None
        self.port = 0

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Keep the transport to answer with."""
        assert isinstance(transport, asyncio.DatagramTransport)
        self.transport = transport
        self.port = transport.get_extra_info("sockname")[1]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Send every prepared answer back to the sender."""
        self.requests.append(data)
        assert self.transport is not None
        for answer in self.answers:
            self.transport.sendto(answer, addr)


async def start(*answers: bytes) -> tuple[FakeAnnouncer, asyncio.DatagramTransport]:
    """Run a fake device on a free local port."""
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        lambda: FakeAnnouncer(*answers), local_addr=("127.0.0.1", 0)
    )
    return protocol, transport


@pytest.fixture
async def announcer() -> AsyncIterator[FakeAnnouncer]:
    """Provide a fake device answering like the real one."""
    protocol, transport = await start(ANSWER)
    yield protocol
    transport.close()


async def test_discover(announcer: FakeAnnouncer) -> None:
    """A device that answers is returned with its address, MAC and port."""
    devices = await async_discover(
        ["127.0.0.1"], timeout=0.2, local_port=0, remote_port=announcer.port
    )
    assert devices == [DEVICE]
    assert announcer.requests == [b"Discovery: Who is out there?"]


async def test_discover_ignores_noise_and_duplicates() -> None:
    """Other products, garbage and repeated answers do not create devices."""
    protocol, transport = await start(
        b"\xff\x00", b"IPX800\r\n00-04-A3-00-00-09\r\n80\r\nIPX800 V4\r\n", ANSWER, ANSWER
    )
    try:
        devices = await async_discover(
            ["127.0.0.1"], timeout=0.2, local_port=0, remote_port=protocol.port
        )
    finally:
        transport.close()
    assert devices == [DEVICE]


async def test_discover_nothing() -> None:
    """A silent network gives an empty list."""
    protocol, transport = await start()
    try:
        assert not await async_discover(
            ["127.0.0.1"], timeout=0.1, local_port=0, remote_port=protocol.port
        )
    finally:
        transport.close()


async def test_discover_port_in_use() -> None:
    """A search port already taken is reported, not hidden."""
    busy = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    busy.bind(("0.0.0.0", 0))  # noqa: S104
    try:
        with pytest.raises(EcoDevices3DiscoveryError, match="Cannot listen"):
            await async_discover(["127.0.0.1"], timeout=0.1, local_port=busy.getsockname()[1])
    finally:
        busy.close()


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"ECODEVICES3\r\n00-04-A3-00-00-01\r\n80\r\n",
        b"ECODEVICES3\r\n00-04-A3-00-00-01\r\n80\r\nIPX800 V5\r\n",
        b"ECODEVICES3\r\nnot-a-mac\r\n80\r\nECODEVICES 3\r\n",
        b"ECODEVICES3\r\n00-04-A3-00-00-01\r\nhttp\r\nECODEVICES 3\r\n",
        b"ECODEVICES3\r\n00-04-A3-00-00-01\r\n0\r\nECODEVICES 3\r\n",
        b"ECODEVICES3\r\n00-04-A3-00-00-01\r\n70000\r\nECODEVICES 3\r\n",
    ],
)
def test_parse_rejects(payload: bytes) -> None:
    """Anything that is not a complete EcoDevices 3 answer is ignored."""
    assert parse_answer(payload, "192.0.2.1") is None


def test_parse_accepts_renamed_device() -> None:
    """The host name is free text, the product line identifies the device."""
    device = parse_answer(b" Maison \r\n00-04-a3-00-00-01\r\n8080\r\necodevices3\r\n", "192.0.2.1")
    assert device == DiscoveredDevice(
        host="192.0.2.1", mac="00:04:a3:00:00:01", port=8080, host_name="Maison"
    )

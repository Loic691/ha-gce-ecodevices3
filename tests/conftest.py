"""Shared fixtures: a local fake EcoDevices 3 replaying captured responses."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qsl, urlsplit

import aiohttp
import pytest

from custom_components.gce_ecodevices3.api import EcoDevices3Client
from custom_components.gce_ecodevices3.discovery import DiscoveredDevice

API_KEY = "test-api-key"
FIXTURES = Path(__file__).parent / "fixtures"

# Like the device: no Content-Length, the end of the body is the connection close.
_HEADERS = b"Connection: close\r\nContent-Type: application/json\r\n\r\n"
_REASONS = {
    200: "OK",
    201: "Created",
    202: "Accepted",
    401: "Unauthorized",
    404: "Not Found",
    500: "Error",
}


def load_fixture(name: str) -> bytes:
    """Return the raw content of a fixture file."""
    return (FIXTURES / name).read_bytes()


def http_response(body: bytes | object, status: int = 200) -> bytes:
    """Build a raw HTTP response shaped like the ones of the device."""
    payload = body if isinstance(body, bytes) else json.dumps(body).encode()
    return f"HTTP/1.1 {status} {_REASONS[status]}\r\n".encode() + _HEADERS + payload


@dataclass
class FakeEd3:
    """A minimal HTTP server standing in for the device."""

    port: int = 0
    requests: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    writes: list[tuple[str, str, object]] = field(default_factory=list)
    """Method, path and JSON body of the requests that are not a GET."""
    _routes: dict[tuple[str, str], list[bytes | None]] = field(default_factory=dict)

    def add(self, path: str, *responses: bytes | None, option: str = "") -> None:
        """Queue raw responses for a route; the last one is repeated.

        ``None`` makes the server keep the connection open without answering.
        """
        self._routes[path, option] = list(responses)

    def add_json(self, path: str, fixture: str, *, status: int = 200, option: str = "") -> None:
        """Serve a JSON fixture file on a route."""
        self.add(path, http_response(load_fixture(fixture), status), option=option)

    def paths(self) -> list[str]:
        """Return the paths requested so far."""
        return [path for path, _ in self.requests]

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Answer one request, then close the connection."""
        head = await reader.readuntil(b"\r\n\r\n")
        method, raw_target = head.split(b" ", 2)[:2]
        target = urlsplit(raw_target.decode())
        if method != b"GET":
            sizes = [
                int(line.split(b":", 1)[1])
                for line in head.lower().split(b"\r\n")
                if line.startswith(b"content-length:")
            ]
            sent = await reader.readexactly(sizes[0]) if sizes else b""
            self.writes.append((method.decode(), target.path, json.loads(sent) if sent else None))
        query = dict(parse_qsl(target.query))
        self.requests.append((target.path, query))
        queue = self._routes.get((target.path, query.get("option", "")))
        if queue is None:
            response: bytes | None = http_response({"Status": "Not found"}, 404)
        else:
            response = queue.pop(0) if len(queue) > 1 else queue[0]
        if response is None:
            await reader.read()
        else:
            writer.write(response)
            await writer.drain()
        writer.close()


@pytest.fixture
async def fake_ed3() -> AsyncIterator[FakeEd3]:
    """Run a fake device on a free local port."""
    fake = FakeEd3()
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
    fake.port = server.sockets[0].getsockname()[1]
    yield fake
    server.close()
    await server.wait_closed()


@pytest.fixture
async def session() -> AsyncIterator[aiohttp.ClientSession]:
    """Provide the HTTP session injected into the client."""
    async with aiohttp.ClientSession() as client_session:
        yield client_session


@pytest.fixture
def client(fake_ed3: FakeEd3, session: aiohttp.ClientSession) -> EcoDevices3Client:
    """Provide a client talking to the fake device."""
    return EcoDevices3Client(session, "127.0.0.1", API_KEY, port=fake_ed3.port, request_timeout=2)


_REAL_NETWORK_TESTS = {"test_api", "test_discovery"}


@pytest.fixture(autouse=True)
def latest_firmware() -> Iterator[AsyncMock]:
    """Replace the reading of the list of firmwares on the site of GCE."""
    with patch(
        "custom_components.gce_ecodevices3.update.async_latest_firmware",
        AsyncMock(return_value="1.4.0"),
    ) as latest:
        yield latest


@pytest.fixture(autouse=True)
def discovered(request: pytest.FixtureRequest) -> Iterator[list[DiscoveredDevice]]:
    """Replace the network search; tests add to the list the devices it must find."""
    devices: list[DiscoveredDevice] = []
    if request.module.__name__.rpartition(".")[2] in _REAL_NETWORK_TESTS:
        yield devices
        return
    with (
        patch(
            "custom_components.gce_ecodevices3.discovery.async_discover",
            AsyncMock(side_effect=lambda *_args, **_kwargs: list(devices)),
        ),
        patch("custom_components.gce_ecodevices3.config_flow.DHCP_RETRY_DELAY", 0),
    ):
        yield devices

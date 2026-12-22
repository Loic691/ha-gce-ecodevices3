"""Tests of the firmware entity and of the reading of the list of GCE."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.gce_ecodevices3.const import DOMAIN
from custom_components.gce_ecodevices3.firmware import (
    async_latest_firmware,
    latest_in,
    normalized,
)

from .ha_common import MAC, mock_entry, patch_system_info

FILES_URL = "https://download.gce-electronics.com/dir.php"
FILES = 'var files = ["ED3.pdf","ED3_V1.00.00.zip","ED3_V1.10.00.zip","ed3_v1.04.00.ZIP"];'


async def setup(hass: HomeAssistant) -> None:
    """Load the integration against the fake device."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


def firmware(hass: HomeAssistant) -> tuple[str, str | None, str | None]:
    """Return the state, the version installed and the latest one of the entity."""
    found = er.async_get(hass).async_get_entity_id("update", DOMAIN, f"{MAC}_firmware")
    assert found is not None
    state = hass.states.get(found)
    assert state is not None
    return state.state, state.attributes["installed_version"], state.attributes["latest_version"]


def test_versions() -> None:
    """Versions are compared whatever the way they are written."""
    assert normalized("1.4.0 ") == "1.4.0"
    assert normalized("V1.04.00") == "1.4.0"
    assert normalized(None) is None
    assert latest_in(FILES) == "1.10.0"
    assert latest_in('var files = ["ED3.pdf"];') is None


async def test_up_to_date(hass: HomeAssistant) -> None:
    """With the latest firmware installed, nothing is to update."""
    await setup(hass)
    assert firmware(hass) == (STATE_OFF, "1.4.0", "1.4.0")


async def test_newer_firmware(hass: HomeAssistant, latest_firmware: AsyncMock) -> None:
    """A newer firmware at GCE is told."""
    latest_firmware.return_value = "1.5.0"
    await setup(hass)
    assert firmware(hass) == (STATE_ON, "1.4.0", "1.5.0")


async def test_site_does_not_answer(
    hass: HomeAssistant, latest_firmware: AsyncMock, freezer: FrozenDateTimeFactory
) -> None:
    """Without the site the version installed is shown; later the last one known is kept."""
    latest_firmware.return_value = None
    await setup(hass)
    assert firmware(hass)[1:] == ("1.4.0", None)

    latest_firmware.return_value = "1.5.0"
    with patch_system_info():
        freezer.tick(timedelta(hours=12, minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert firmware(hass) == (STATE_ON, "1.4.0", "1.5.0")

        latest_firmware.return_value = None
        freezer.tick(timedelta(hours=12, minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert firmware(hass) == (STATE_ON, "1.4.0", "1.5.0")


async def test_list_of_gce_is_read(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The highest package of the list is the latest firmware."""
    aioclient_mock.get(FILES_URL, text=FILES)  # type: ignore[no-untyped-call]
    assert await async_latest_firmware(async_get_clientsession(hass)) == "1.10.0"


@pytest.mark.parametrize(
    "failure", [{"status": 503}, {"exc": aiohttp.ClientError}, {"exc": TimeoutError}]
)
async def test_list_of_gce_cannot_be_read(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, failure: dict[str, object]
) -> None:
    """A site that fails or does not answer gives no version."""
    aioclient_mock.get(FILES_URL, **failure)  # type: ignore[no-untyped-call]
    assert await async_latest_firmware(async_get_clientsession(hass)) is None

"""Tests of the setup and unload of a config entry."""

from __future__ import annotations

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
import pytest

from custom_components.gce_ecodevices3.api import (
    EcoDevices3AuthError,
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
    EcoDevices3ResponseError,
)

from .ha_common import OTHER_MAC, mock_entry, patch_system_info, system_info


async def test_setup_and_unload(hass: HomeAssistant) -> None:
    """The entry loads, keeps its client, then unloads."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert isinstance(entry.runtime_data.client, EcoDevices3Client)
    assert entry.runtime_data.client.base_url == "http://192.0.2.10"
    assert entry.runtime_data.system_info == system_info()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    # mypy narrowed the state to LOADED above and cannot see that unloading changes it.
    assert entry.state is ConfigEntryState.NOT_LOADED  # type: ignore[comparison-overlap]


@pytest.mark.parametrize("error", [EcoDevices3ConnectionError("x"), EcoDevices3ResponseError("x")])
async def test_setup_retries_when_device_is_unavailable(
    hass: HomeAssistant, error: EcoDevices3Error
) -> None:
    """A device that does not answer properly is retried later."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info(error):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_starts_reauth_when_key_is_refused(hass: HomeAssistant) -> None:
    """A refused API key asks the user for a new one."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info(EcoDevices3AuthError("x")):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_setup_fails_on_another_device(hass: HomeAssistant) -> None:
    """Another device at the configured address is never used."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info(system_info(OTHER_MAC)):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize("error", [EcoDevices3ConnectionError("x"), EcoDevices3ResponseError("x")])
async def test_setup_retries_when_first_read_fails(
    hass: HomeAssistant, error: EcoDevices3Error
) -> None:
    """A device that identifies itself but cannot be read is retried later."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info(ed3=error):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_starts_reauth_when_first_read_is_refused(hass: HomeAssistant) -> None:
    """A key refused during the first read asks the user for a new one."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch_system_info(ed3=EcoDevices3AuthError("x")):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]

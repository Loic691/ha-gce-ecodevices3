"""Tests of the config flow."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_DHCP, SOURCE_USER
from homeassistant.const import CONF_API_KEY, CONF_DEVICE, CONF_HOST, CONF_PORT, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.gce_ecodevices3.api import (
    EcoDevices3AuthError,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
    EcoDevices3ResponseError,
)
from custom_components.gce_ecodevices3.const import DOMAIN
from custom_components.gce_ecodevices3.discovery import DiscoveredDevice

from .ha_common import (
    MAC,
    OTHER_MAC,
    USER_INPUT,
    found,
    mock_entry,
    patch_system_info,
    system_info,
)

DHCP = DhcpServiceInfo(ip="192.0.2.10", hostname="ecodevices3", macaddress="0004a3000001")

ERRORS = [
    (EcoDevices3AuthError("x"), "invalid_auth"),
    (EcoDevices3ConnectionError("x"), "cannot_connect"),
    (EcoDevices3ResponseError("x"), "invalid_response"),
]


def settings(entry: MockConfigEntry) -> dict[str, Any]:
    """Return the data of an entry without the webhook identifier the integration adds."""
    return {key: value for key, value in entry.data.items() if key != CONF_WEBHOOK_ID}


async def test_user_flow(hass: HomeAssistant) -> None:
    """A device is added with its MAC address as unique id."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_HOST: " 192.0.2.10 "}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ECODEVICES3"
    assert result["data"] == USER_INPUT
    assert result["result"].unique_id == MAC


async def test_user_flow_default_port_and_title(hass: HomeAssistant) -> None:
    """The port defaults to 80 and a device without a name gets a default title."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    info = system_info()
    nameless = type(info)(
        mac=info.mac,
        product_name=info.product_name,
        family=info.family,
        host_name=None,
        firmware_version=info.firmware_version,
        compiled=info.compiled,
    )
    with patch_system_info(nameless):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.10", CONF_API_KEY: "test-api-key"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "EcoDevices 3"
    assert result["data"][CONF_PORT] == 80


@pytest.mark.parametrize(("error", "reason"), ERRORS)
async def test_user_flow_errors_then_recovers(
    hass: HomeAssistant, error: EcoDevices3Error, reason: str
) -> None:
    """Each failure is shown in the form and the user can try again."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch_system_info(error):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}

    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_invalid_host(hass: HomeAssistant) -> None:
    """A host that cannot be put in a URL is refused without any request."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch_system_info() as mock:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_HOST: "http://192.0.2.10/"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_HOST: "invalid_host"}
        mock.assert_not_awaited()

        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_already_configured(hass: HomeAssistant) -> None:
    """The same device cannot be added twice, even at another address."""
    mock_entry().add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_HOST: "192.0.2.99"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_flow(hass: HomeAssistant) -> None:
    """A new API key replaces the refused one."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new-key"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert settings(entry) == {**USER_INPUT, CONF_API_KEY: "new-key"}


@pytest.mark.parametrize(("error", "reason"), ERRORS)
async def test_reauth_flow_errors_then_recovers(
    hass: HomeAssistant, error: EcoDevices3Error, reason: str
) -> None:
    """A failure keeps the reauthentication form open."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with patch_system_info(error):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new-key"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}
    assert settings(entry) == USER_INPUT

    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new-key"}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"


async def test_reauth_flow_wrong_device(hass: HomeAssistant) -> None:
    """A key accepted by another device is not stored."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with patch_system_info(system_info(OTHER_MAC)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new-key"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert settings(entry) == USER_INPUT


async def test_reconfigure_flow(hass: HomeAssistant) -> None:
    """The address changes, the API key is kept."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    hass.config.internal_url = "http://192.0.2.1:8123"
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    # The dialog gives the address a push of the device must call.
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    placeholders = result["description_placeholders"]
    assert placeholders is not None
    assert placeholders["webhook_url"] == f"http://192.0.2.1:8123/api/webhook/{webhook_id}"

    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.20", CONF_PORT: 8080}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        **USER_INPUT,
        CONF_HOST: "192.0.2.20",
        CONF_PORT: 8080,
        CONF_WEBHOOK_ID: webhook_id,
    }
    assert entry.unique_id == MAC


async def test_reconfigure_flow_without_known_address(hass: HomeAssistant) -> None:
    """When Home Assistant does not know its own address, the path alone is given."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    with patch(
        "custom_components.gce_ecodevices3.config_flow.webhook.async_generate_url",
        side_effect=NoURLAvailableError,
    ):
        result = await entry.start_reconfigure_flow(hass)
    placeholders = result["description_placeholders"]
    assert placeholders is not None
    assert placeholders["webhook_url"] == f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}"


@pytest.mark.parametrize(("error", "reason"), ERRORS)
async def test_reconfigure_flow_errors_then_recovers(
    hass: HomeAssistant, error: EcoDevices3Error, reason: str
) -> None:
    """A failure keeps the reconfiguration form open."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    with patch_system_info(error):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.20", CONF_PORT: 80}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}
    assert settings(entry) == USER_INPUT

    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.20", CONF_PORT: 80}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"


async def test_reconfigure_flow_wrong_device(hass: HomeAssistant) -> None:
    """The new address must lead to the same device."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    with patch_system_info(system_info(OTHER_MAC)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.20", CONF_PORT: 80}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert settings(entry) == USER_INPUT


async def test_user_flow_with_devices_found(
    hass: HomeAssistant, discovered: list[DiscoveredDevice]
) -> None:
    """A device found on the network only needs its API key."""
    discovered.append(found(port=8080))
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["pick_device", "manual"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "pick_device"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick_device"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE: MAC})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovered"
    assert result["description_placeholders"] == {"name": "ECODEVICES3", "host": "192.0.2.10"}

    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "test-api-key"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ECODEVICES3"
    assert result["data"] == {**USER_INPUT, CONF_PORT: 8080}
    assert result["result"].unique_id == MAC


async def test_user_flow_manual_despite_devices_found(
    hass: HomeAssistant, discovered: list[DiscoveredDevice]
) -> None:
    """The address can still be typed when devices were found."""
    discovered.append(found(host="192.0.2.50", mac=OTHER_MAC))
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "manual"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_hides_configured_devices(
    hass: HomeAssistant, discovered: list[DiscoveredDevice]
) -> None:
    """A device already configured is not offered again."""
    mock_entry().add_to_hass(hass)
    discovered.append(found())
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"


@pytest.mark.parametrize(("error", "reason"), ERRORS)
async def test_discovered_errors_then_recovers(
    hass: HomeAssistant, discovered: list[DiscoveredDevice], error: EcoDevices3Error, reason: str
) -> None:
    """A failure keeps the API key form open."""
    discovered.append(found())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP
    )
    assert result["step_id"] == "discovered"
    with patch_system_info(error):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "test-api-key"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}

    with patch_system_info():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "test-api-key"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == USER_INPUT


async def test_discovered_wrong_device(
    hass: HomeAssistant, discovered: list[DiscoveredDevice]
) -> None:
    """The web interface must belong to the device that answered the search."""
    discovered.append(found())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP
    )
    with patch_system_info(system_info(OTHER_MAC)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "test-api-key"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"


async def test_dhcp_flow_ignores_other_products(
    hass: HomeAssistant, discovered: list[DiscoveredDevice]
) -> None:
    """A device with the same MAC prefix that is not an EcoDevices 3 is dropped."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ecodevices3"

    discovered.append(found(mac=OTHER_MAC))
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ecodevices3"


async def test_dhcp_flow_updates_known_device(hass: HomeAssistant) -> None:
    """A configured device seen at a new address gets its address updated."""
    entry = mock_entry()
    entry.add_to_hass(hass)
    moved = DhcpServiceInfo(ip="192.0.2.77", hostname="ecodevices3", macaddress="0004a3000001")
    with patch_system_info():
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_DHCP}, data=moved
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "192.0.2.77"


async def test_dhcp_flow_asks_again(
    hass: HomeAssistant, discovered: list[DiscoveredDevice]
) -> None:
    """A device that does not answer at once is asked again before giving up."""
    waits = 0

    async def wait(_delay: float) -> None:
        nonlocal waits
        waits += 1
        if waits == 2:
            discovered.append(found())

    with patch("custom_components.gce_ecodevices3.config_flow.asyncio.sleep", wait):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP
        )
    assert waits == 2
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovered"

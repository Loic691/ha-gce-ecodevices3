"""Asynchronous client for the local HTTP API of the GCE EcoDevices 3.

This module does not depend on Home Assistant. The HTTP session is provided by
the caller. The API key is sent as a query parameter, as required by the
device, and is never included in an exception message.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import json
import logging
import math
from typing import Any, Final

import aiohttp
from yarl import URL

from .models import (
    Ed3Data,
    LoggerConfig,
    LoggerState,
    LoggerUnit,
    PeriodLog,
    Pulse,
    Push,
    Relay,
    Rule,
    Scene,
    SystemInfo,
    Tariff,
    TariffUnit,
    TicConfig,
    TicData,
    Tore,
    Weather,
    X8RExtension,
)

DEFAULT_PORT: Final = 80
DEFAULT_TIMEOUT: Final = 10.0

_INDEX_MASK: Final = 0xFFFF
_MAC_LENGTH: Final = 12
_OK_STATUSES: Final = frozenset({200, 201, 202})
# A rule and a scene hold their identifiers in lists of this fixed size.
_SLOTS: Final = 12
_AUTH_STATUSES: Final = frozenset({401, 403})

# Firmware 1.4.0 answers a "filter_logs" request with the expected response
# followed by a second, unsolicited one on the same connection. Depending on
# how the bytes are split on the network, aiohttp accepts the first response
# or rejects the exchange. Only that failure is retried.
_PERIOD_LOG_ATTEMPTS: Final = 5
_EXTRA_RESPONSE_MARKER: Final = "Connection: close"


_LOGGER = logging.getLogger(__name__)

# Never written to the log: the request of a push holds the address of the webhook.
_HIDDEN_FIELDS: Final = frozenset({"Uri"})


def _loggable(payload: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Return what is sent, without what must not be written to the log."""
    if payload is None:
        return None
    return {key: "***" if key in _HIDDEN_FIELDS else value for key, value in payload.items()}


class EcoDevices3Error(Exception):
    """Base error of the EcoDevices 3 client."""


class EcoDevices3ConnectionError(EcoDevices3Error):
    """The device cannot be reached."""


class EcoDevices3AuthError(EcoDevices3Error):
    """The device refused the API key."""


class EcoDevices3ResponseError(EcoDevices3Error):
    """The device sent a response that cannot be used."""


def _number(value: object) -> float | None:
    """Return a finite number from a JSON number or a numeric string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _integer(value: object) -> int | None:
    """Return an integer from a JSON number or a numeric string."""
    number = _number(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _linked_id(value: object) -> int | None:
    """Return an object identifier, ``0`` meaning that nothing is linked."""
    return _integer(value) or None


def _text(value: object) -> str | None:
    """Return a stripped, non empty string."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _boolean(value: object) -> bool | None:
    """Return a JSON boolean."""
    return value if isinstance(value, bool) else None


def _item(values: object, index: int) -> object:
    """Return an item of a JSON array, or ``None`` when it does not exist."""
    if isinstance(values, list) and index < len(values):
        return values[index]
    return None


def _size(payload: Mapping[str, Any], *keys: str) -> int:
    """Return the length of the longest JSON array found under the keys."""
    return max(
        (len(payload[key]) for key in keys if isinstance(payload.get(key), list)),
        default=0,
    )


def _mapping(payload: object) -> dict[str, Any]:
    """Check that a decoded response is a JSON object."""
    if not isinstance(payload, dict):
        raise EcoDevices3ResponseError("Unexpected response: a JSON object was expected")
    return payload


def _mappings(payload: object) -> list[dict[str, Any]]:
    """Check that a decoded response is a JSON array and keep its objects."""
    if not isinstance(payload, list):
        raise EcoDevices3ResponseError("Unexpected response: a JSON array was expected")
    return [item for item in payload if isinstance(item, dict)]


def _mac(value: object) -> str:
    """Return a normalized MAC address."""
    digits = "".join(char for char in str(value).lower() if char in "0123456789abcdef")
    if not isinstance(value, str) or len(digits) != _MAC_LENGTH:
        raise EcoDevices3ResponseError("Unexpected response: no valid MAC address")
    return ":".join(digits[pos : pos + 2] for pos in range(0, _MAC_LENGTH, 2))


def _relays(names: object, states: object) -> tuple[Relay, ...]:
    """Build relays from their parallel JSON arrays."""
    count = max(
        (len(values) for values in (names, states) if isinstance(values, list)),
        default=0,
    )
    return tuple(
        Relay(
            number=pos + 1,
            name=_text(_item(names, pos)),
            is_on=_boolean(_item(states, pos)),
        )
        for pos in range(count)
    )


def _identifiers(values: object) -> tuple[int, ...]:
    """Return the identifiers of a JSON array, without its unusable items."""
    if not isinstance(values, list):
        return ()
    return tuple(number for number in map(_integer, values) if number is not None)


def _without_unused(values: tuple[int, ...]) -> tuple[int, ...]:
    """Drop the unused slots, filled with ``0``, at the end of a fixed list."""
    used = len(values)
    while used and values[used - 1] == 0:
        used -= 1
    return values[:used]


def _slots(values: Sequence[int]) -> list[int]:
    """Fill a list of identifiers with ``0`` up to its fixed size."""
    if len(values) > _SLOTS:
        raise ValueError(f"At most {_SLOTS} values fit")
    return [*values, *([0] * (_SLOTS - len(values)))]


def _created_id(payload: object) -> int:
    """Return the identifier the device gave to what it just created."""
    object_id = _integer(_mapping(payload).get("_id"))
    if object_id is None:
        raise EcoDevices3ResponseError("The device did not name what it created")
    return object_id


def _relay_number(relay: int) -> int:
    """Check a relay number, which starts at 1 on the device."""
    if relay < 1:
        raise ValueError("Relay numbers start at 1")
    return relay


class EcoDevices3Client:
    """Client for one EcoDevices 3."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        api_key: str,
        *,
        port: int = DEFAULT_PORT,
        request_timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._api_key = api_key
        self._base = URL.build(scheme="http", host=host, port=port)
        self._timeout = aiohttp.ClientTimeout(total=request_timeout)

    @property
    def base_url(self) -> str:
        """URL of the web interface of the device."""
        return str(self._base)

    async def _request(  # noqa: PLR0913 - one value per part of the request
        self,
        path: str,
        params: Mapping[str, str] | None = None,
        *,
        attempts: int = 1,
        decode: bool = True,
        method: str = "GET",
        payload: Mapping[str, Any] | None = None,
    ) -> Any:
        """Send a request, a GET unless told otherwise, and return the decoded JSON response."""
        query = {**(params or {}), "ApiKey": self._api_key}
        url = self._base.with_path(path)
        # Every reading and every change can be followed in the debug log. The API key
        # and the address of the device are never written, nor what the device answers:
        # it may hold the address of the webhook or where the device is.
        sent = (method, path, dict(params or {}), _loggable(payload))
        while True:
            attempts -= 1
            try:
                async with self._session.request(
                    method,
                    url,
                    params=query,
                    json=payload,
                    timeout=self._timeout,
                    allow_redirects=False,
                ) as response:
                    status = response.status
                    body = await response.read()
            except aiohttp.ClientResponseError as err:
                if attempts > 0 and _EXTRA_RESPONSE_MARKER in err.message:
                    continue
                _LOGGER.debug("%s %s %s %s: malformed HTTP response", *sent)
                raise EcoDevices3ResponseError("Malformed HTTP response") from None
            except TimeoutError:
                _LOGGER.debug("%s %s %s %s: no answer in time", *sent)
                raise EcoDevices3ConnectionError("Timeout while waiting for the device") from None
            except aiohttp.ClientError as err:
                _LOGGER.debug("%s %s %s %s: %s", *sent, type(err).__name__)
                raise EcoDevices3ConnectionError(
                    f"Cannot reach the device ({type(err).__name__})"
                ) from None
            break

        _LOGGER.debug("%s %s %s %s: HTTP %s, %s bytes", *sent, status, len(body))
        if status in _AUTH_STATUSES:
            raise EcoDevices3AuthError("The device refused the API key")
        if status not in _OK_STATUSES:
            raise EcoDevices3ResponseError(f"Unexpected HTTP status {status}")
        if not decode:
            return None
        try:
            return json.loads(body)
        except ValueError:
            raise EcoDevices3ResponseError("The response is not valid JSON") from None

    async def async_get_system_info(self) -> SystemInfo:
        """Return the identity of the device."""
        payload = _mapping(await self._request("/api/system/info"))
        return SystemInfo(
            mac=_mac(payload.get("macAdress")),
            product_name=_text(payload.get("productName")),
            family=_text(payload.get("familyDevice")),
            host_name=_text(payload.get("hostName")),
            firmware_version=_text(payload.get("firmwareVersion")),
            compiled=_text(payload.get("compiled")),
        )

    async def async_get_ed3(self) -> Ed3Data:
        """Return the configuration and the state of the main device object."""
        payload = _mapping(await self._request("/api/object/ed3/0"))
        tores = tuple(
            Tore(
                number=pos + 1,
                name=_text(_item(payload.get("ToreName"), pos)),
                rating=_number(_item(payload.get("ConsoTore"), pos)),
                logger_id=_linked_id(_item(payload.get("ID_Logger_tore"), pos)),
                negative_logger_id=_linked_id(_item(payload.get("ID_Logger_tore_neg"), pos)),
                current=_number(_item(payload.get("irms"), pos)),
                power=_number(_item(payload.get("puissance"), pos)),
                apparent_power=_number(_item(payload.get("puissanceApp"), pos)),
                power_factor=_number(_item(payload.get("cosphi"), pos)),
            )
            for pos in range(_size(payload, "ToreName", "irms", "puissance"))
        )
        pulses = tuple(
            Pulse(
                number=pos + 1,
                name=_text(_item(payload.get("PulseName"), pos)),
                weight=_number(_item(payload.get("ConsoPulse"), pos)),
                logger_id=_linked_id(_item(payload.get("ID_Logger_pulse"), pos)),
                is_active=_boolean(_item(payload.get("Pulse_state"), pos)),
                count=_number(_item(payload.get("Pulse_cpt"), pos)),
                instant=_number(_item(payload.get("Pulse_inst"), pos)),
                consumption=_number(_item(payload.get("Pulse_conso"), pos)),
            )
            for pos in range(_size(payload, "PulseName", "Pulse_state", "Pulse_inst"))
        )
        return Ed3Data(
            object_id=_integer(payload.get("_id")),
            name=_text(payload.get("name")),
            error_status=_text(payload.get("errorStatus")),
            voltage=_number(payload.get("urms")),
            power_factor=_number(payload.get("powerFactor")),
            tores=tores,
            pulses=pulses,
            relays=_relays(payload.get("RelayName"), payload.get("Relay_state")),
        )

    async def async_get_tic_config(self) -> TicConfig | None:
        """Return the configuration of the teleinformation input, if any."""
        items = _mappings(await self._request("/api/object/tic"))
        if not items:
            return None
        payload = items[0]
        logger_ids = payload.get("ID_Compteur")
        return TicConfig(
            object_id=_integer(payload.get("_id")),
            name=_text(payload.get("name")),
            mode=_text(payload.get("mode")),
            tariff=_text(payload.get("Tarif")),
            option=_text(payload.get("Option")),
            error_status=_text(payload.get("errorStatus")),
            corrupted_frames=_integer(payload.get("nbFrameCorrupted")),
            logger_ids=tuple(
                ident
                for ident in map(_linked_id, logger_ids if isinstance(logger_ids, list) else [])
                if ident is not None
            ),
        )

    async def async_get_tic(self) -> TicData:
        """Return the last teleinformation frame."""
        payload = _mapping(await self._request("/api/object/tic/0", {"option": "filter_state"}))
        values: dict[str, int | float | str] = {}
        for label, value in payload.items():
            if label == "_id":
                continue
            if isinstance(value, str):
                if text := value.strip():
                    values[label] = text
            elif (number := _number(value)) is not None:
                values[label] = int(number) if number.is_integer() else number
        return TicData(object_id=_integer(payload.get("_id")), values=values)

    async def async_get_loggers(self) -> tuple[LoggerConfig, ...]:
        """Return the configuration of every counter."""
        loggers: list[LoggerConfig] = []
        for payload in _mappings(await self._request("/api/object/core_logger")):
            if (logger_id := _linked_id(payload.get("_id"))) is None:
                continue
            unit = _integer(payload.get("unit"))
            loggers.append(
                LoggerConfig(
                    logger_id=logger_id,
                    name=_text(payload.get("name")),
                    source_id=_linked_id(payload.get("sourceMesure")),
                    unit=LoggerUnit(unit) if unit is not None and unit in LoggerUnit else None,
                )
            )
        return tuple(loggers)

    async def async_get_logger_states(self) -> dict[int, LoggerState]:
        """Return the state of every counter, keyed by counter identifier."""
        states: dict[int, LoggerState] = {}
        payloads = _mappings(
            await self._request("/api/object/core_logger", {"option": "filter_state"})
        )
        for payload in payloads:
            if (logger_id := _linked_id(payload.get("_id"))) is None:
                continue
            states[logger_id] = LoggerState(
                logger_id=logger_id,
                index=_number(payload.get("index")),
                price_index=_number(payload.get("indexprix")),
                average=_number(payload.get("moyenne")),
                maximum=_number(payload.get("instMax")),
                minimum=_number(payload.get("instMin")),
            )
        return states

    async def async_get_tariffs(self) -> dict[int, Tariff]:
        """Return the tariffs entered on the device, keyed by tariff identifier."""
        tariffs: dict[int, Tariff] = {}
        for payload in _mappings(await self._request("/api/object/tarif")):
            if (tariff_id := _linked_id(payload.get("_id"))) is None:
                continue
            unit = _integer(payload.get("tarif"))
            tariffs[tariff_id] = Tariff(
                tariff_id=tariff_id,
                name=_text(payload.get("name")),
                value=_number(payload.get("value")),
                unit=TariffUnit(unit) if unit is not None and unit in TariffUnit else None,
            )
        return tariffs

    async def async_get_weather(self) -> Weather | None:
        """Return the current weather of the dashboard, ``None`` when it is turned off."""
        payload = _mapping(await self._request("/api/plugin/weather"))
        if payload.get("bEnable") is not True:
            return None
        return Weather(
            temperature=_number(payload.get("temperature")),
            humidity=_number(payload.get("humidity")),
            pressure=_number(payload.get("pressure")),
            wind_speed=_number(payload.get("windSpeed")),
            clouds=_number(payload.get("clouds")),
        )

    async def async_get_daily_log(
        self, logger_id: int, start: datetime, *, euros: bool = False
    ) -> PeriodLog:
        """Return the hourly consumption of a counter for the day starting at ``start``.

        Values are in kWh for an energy counter and in litres for a water one,
        or in euros with ``euros``. ``start`` must be timezone aware; the device
        returns the values logged from that instant.
        """
        items = _mappings(
            await self._request(
                f"/api/object/core_logger/{logger_id}",
                {
                    "option": "filter_logs",
                    "debut": str(int(start.timestamp())),
                    "preset": "jour",
                    "mode": "index",
                    "unite": "euro" if euros else "kwh",
                },
                attempts=_PERIOD_LOG_ATTEMPTS,
            )
        )
        if not items:
            raise EcoDevices3ResponseError("Unexpected response: no log returned")
        payload = items[0]
        values = payload.get("Values")
        timestamps = payload.get("Timestamp")
        return PeriodLog(
            values=tuple(map(_number, values if isinstance(values, list) else [])),
            timestamps=tuple(map(_integer, timestamps if isinstance(timestamps, list) else [])),
            total=_number(payload.get("total_periode_log")),
        )

    async def async_get_x8r(self) -> tuple[X8RExtension, ...]:
        """Return the X-8R relay extensions."""
        extensions: list[X8RExtension] = []
        for position, payload in enumerate(_mappings(await self._request("/api/ebx/x8r"))):
            object_id = _integer(payload.get("_id"))
            extensions.append(
                X8RExtension(
                    index=position if object_id is None else object_id & _INDEX_MASK,
                    object_id=object_id,
                    name=_text(payload.get("name")),
                    code=_text(payload.get("codeExt")),
                    error_status=_text(payload.get("errorStatus")),
                    relays=_relays(payload.get("RelayName"), payload.get("state")),
                )
            )
        return tuple(extensions)

    async def async_get_memory(self) -> list[dict[str, Any]]:
        """Return how full each table of the device is, and whether it is marked corrupted.

        The device works the mark out when it starts, not afterwards. The route is
        not in the API documentation of the manufacturer.
        """
        return [
            {
                "table": name,
                "used": _integer(payload.get("used")),
                "capacity": _integer(payload.get("capacity")),
                "corrupted": _boolean(payload.get("bCorrupted")),
                # Set when the table was written by an older firmware and waits for
                # the upgrade the web interface of the device offers.
                "to_upgrade": _boolean(payload.get("bUpgrade")),
            }
            for payload in _mappings(await self._request("/api/system/globalUsage"))
            if (name := _text(payload.get("name"))) is not None
        ]

    async def async_get_pushes(self) -> tuple[Push, ...]:
        """Return the push objects, without the path they call nor their credentials."""
        return tuple(
            Push(
                object_id=object_id,
                name=_text(payload.get("name")),
                address=_text(payload.get("addressIP")),
                port=_integer(payload.get("port")),
                method=_text(payload.get("method")),
            )
            for payload in _mappings(await self._request("/api/object/push"))
            if (object_id := _integer(payload.get("_id"))) is not None
        )

    async def async_get_scenes(self) -> tuple[Scene, ...]:
        """Return the scenes of the scenario engine.

        The route is not in the API documentation of the manufacturer.
        """
        return tuple(
            Scene(
                object_id=object_id,
                name=_text(payload.get("name")),
                rule_ids=_without_unused(_identifiers(payload.get("ruleList"))),
                is_enabled=_boolean(payload.get("ioEnable")),
            )
            for payload in _mappings(await self._request("/api/rule-engine/scene"))
            if (object_id := _integer(payload.get("_id"))) is not None
        )

    async def async_get_rules(self) -> tuple[Rule, ...]:
        """Return the rules of the scenario engine.

        The route is not in the API documentation of the manufacturer.
        """
        return tuple(
            Rule(
                object_id=object_id,
                name=_text(payload.get("name")),
                inputs=_identifiers(payload.get("inputList")),
                outputs=_without_unused(_identifiers(payload.get("outputList"))),
                is_enabled=_boolean(payload.get("ioEnable")),
            )
            for payload in _mappings(await self._request("/api/rule-engine/rule"))
            if (object_id := _integer(payload.get("_id"))) is not None
        )

    async def async_get_push_request(self, push_id: int) -> str | None:
        """Return the path and the query a push calls.

        The option that gives them is not in the API documentation of the manufacturer.
        """
        payload = _mapping(
            await self._request(f"/api/object/push/{push_id}", {"option": "filter_state"})
        )
        return _text(payload.get("Uri"))

    async def async_set_push(self, push_id: int, *, address: str, port: int, uri: str) -> None:
        """Set where a push calls. Its other settings are left as they are."""
        await self._request(
            f"/api/object/push/{push_id}",
            method="PUT",
            payload={"addressIP": address, "port": port, "Uri": uri},
            decode=False,
        )

    async def async_create_scene(self, name: str) -> int:
        """Create an empty scene and return its identifier."""
        return _created_id(
            await self._request("/api/rule-engine/scene", method="POST", payload={"name": name})
        )

    async def async_create_rule(
        self, name: str, inputs: Sequence[int], outputs: Sequence[int]
    ) -> int:
        """Create a rule and return its identifier. It runs once it is in a scene."""
        return _created_id(
            await self._request(
                "/api/rule-engine/rule",
                method="POST",
                payload={
                    "name": name,
                    "inputList": list(inputs),
                    "outputList": _slots(outputs),
                    "ioEnable": True,
                },
            )
        )

    async def async_set_scene_rules(self, scene_id: int, rule_ids: Sequence[int]) -> None:
        """Put rules in a scene, in place of the ones it held."""
        await self._request(
            f"/api/rule-engine/scene/{scene_id}",
            {"option": "filter_id"},
            method="PUT",
            payload={"ruleList": _slots(rule_ids)},
            decode=False,
        )

    async def async_delete_rule(self, rule_id: int) -> None:
        """Delete a rule."""
        await self._request(f"/api/rule-engine/rule/{rule_id}", method="DELETE", decode=False)

    async def async_delete_scene(self, scene_id: int) -> None:
        """Delete a scene. Its rules are not deleted with it."""
        await self._request(f"/api/rule-engine/scene/{scene_id}", method="DELETE", decode=False)

    async def async_set_relay(self, relay: int, on: bool) -> None:
        """Switch one relay of the device, numbered from 1."""
        action = "SetOnR" if on else "SetOffR"
        await self._request(f"/api/object/ed3/0/{action}/{_relay_number(relay)}", decode=False)

    async def async_set_x8r_relay(self, extension: int, relay: int, on: bool) -> None:
        """Switch one relay of an X-8R extension, numbered from 1."""
        action = "SetOnR" if on else "SetOffR"
        await self._request(
            f"/api/ebx/x8r/{extension}/{action}/{_relay_number(relay)}", decode=False
        )

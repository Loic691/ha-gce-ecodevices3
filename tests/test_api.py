"""Tests of the EcoDevices 3 API client against a local fake device."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
from typing import Any

import aiohttp
import pytest

from custom_components.gce_ecodevices3.api import (
    EcoDevices3AuthError,
    EcoDevices3Client,
    EcoDevices3ConnectionError,
    EcoDevices3Error,
    EcoDevices3ResponseError,
)
from custom_components.gce_ecodevices3.models import (
    LoggerConfig,
    LoggerKind,
    LoggerUnit,
    TariffUnit,
    Weather,
)

from .conftest import API_KEY, FakeEd3, http_response, load_fixture

# These tests talk to a fake device on 127.0.0.1; Home Assistant's test plugin
# blocks every socket unless a test asks for them.
pytestmark = pytest.mark.usefixtures("socket_enabled")

DAY = datetime(2026, 12, 22, tzinfo=UTC)
LOG_PATH = "/api/object/core_logger/851979"
DOUBLE_RESPONSE = load_fixture("filter_logs_double_response.http")
SINGLE_RESPONSE = DOUBLE_RESPONSE[: DOUBLE_RESPONSE.index(b"HTTP/1.1 200 OK")]


def fixture_json(name: str) -> Any:
    """Return a decoded JSON fixture."""
    return json.loads(load_fixture(name))


async def test_system_info(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """The identity is read and normalized."""
    fake_ed3.add_json("/api/system/info", "system_info.json")

    info = await client.async_get_system_info()

    assert info.mac == "00:04:a3:00:00:01"
    assert info.product_name == "ECODEVICES3"
    assert info.family == "X-Devices"
    assert info.host_name == "ECODEVICES3"
    assert info.firmware_version == "1.4.0"
    assert info.compiled == "Dec  4 2026 14:50:48"
    assert fake_ed3.requests == [("/api/system/info", {"ApiKey": API_KEY})]
    assert client.base_url == f"http://127.0.0.1:{fake_ed3.port}"


@pytest.mark.parametrize("mac", [None, "", "00-04-A3", 12, "zz-zz-zz-zz-zz-zz"])
async def test_system_info_without_mac(
    fake_ed3: FakeEd3, client: EcoDevices3Client, mac: object
) -> None:
    """A response without a usable MAC address is rejected."""
    fake_ed3.add("/api/system/info", http_response({"macAdress": mac}))

    with pytest.raises(EcoDevices3ResponseError, match="MAC"):
        await client.async_get_system_info()


async def test_ed3(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """The main object is read, with numbers sent as strings (firmware 1.4.0)."""
    fake_ed3.add_json("/api/object/ed3/0", "ed3.json")

    data = await client.async_get_ed3()

    assert data.object_id == 1245184
    assert data.name == "ED3"
    assert data.error_status == "0x0000"
    assert data.voltage == pytest.approx(228.5745)
    assert data.power_factor == pytest.approx(66.6927)

    assert [tore.number for tore in data.tores] == [1, 2, 3, 4, 5, 6, 7, 8]
    first, second = data.tores[0], data.tores[1]
    assert first.name == "Tore 1"
    assert first.rating == 50
    assert first.logger_id == 851979
    assert first.negative_logger_id == 851987
    assert first.current == 3729
    assert first.power == 564
    assert first.apparent_power == 852
    assert first.power_factor == pytest.approx(66.6927)
    assert second.logger_id == 851980
    assert second.negative_logger_id is None
    assert second.power == 0

    assert [pulse.name for pulse in data.pulses] == ["Eau", "Pulse 2", "Pulse 3", "Pulse 4"]
    water = data.pulses[0]
    assert water.weight == 1000
    assert water.logger_id == 851993
    assert water.is_active is False
    assert (water.count, water.instant, water.consumption) == (0, 0, 0)
    assert data.pulses[1].logger_id is None

    assert [(relay.number, relay.name, relay.is_on) for relay in data.relays] == [
        (1, "Relay 1", False),
        (2, "Relay 2", False),
    ]


async def test_ed3_tolerates_other_shapes(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Numbers as numbers, invalid values and missing keys never become zero."""
    fake_ed3.add(
        "/api/object/ed3/0",
        http_response(
            {
                "irms": [1500, "abc", None, True, "inf", " 12.5 "],
                "puissance": [330.5],
                "cosphi": "not a list",
                "Relay_state": [True],
                "urms": "bad",
            }
        ),
    )

    data = await client.async_get_ed3()

    assert [tore.current for tore in data.tores] == [1500, None, None, None, None, 12.5]
    assert data.tores[0].power == 330.5
    assert data.tores[1].power is None
    assert data.tores[0].power_factor is None
    assert data.tores[0].name is None
    assert data.tores[0].logger_id is None
    assert data.voltage is None
    assert data.object_id is None
    assert data.pulses == ()
    assert [(relay.name, relay.is_on) for relay in data.relays] == [(None, True)]


async def test_tic(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """The teleinformation frame keeps its labels, with stripped texts."""
    fake_ed3.add_json("/api/object/tic/0", "tic_state.json", option="filter_state")

    tic = await client.async_get_tic()

    assert tic.object_id == 1048576
    assert "_id" not in tic.values
    assert tic.values["EASF01"] == 29082018
    assert tic.values["EAIT"] == 641551
    assert tic.values["LTARF"] == "HEURE  CREUSE"
    assert tic.values["ADSC"] == "000000000000"
    assert tic.values["NTARF"] == 1
    assert isinstance(tic.values["EAST"], int)
    assert fake_ed3.requests == [
        ("/api/object/tic/0", {"option": "filter_state", "ApiKey": API_KEY})
    ]


async def test_tic_drops_unusable_values(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Empty texts and non scalar values are left out; decimals are kept."""
    fake_ed3.add(
        "/api/object/tic/0",
        http_response({"MSG1": "   ", "EAST": None, "X": [1], "total": 12.5, "OK": True}),
        option="filter_state",
    )

    tic = await client.async_get_tic()

    assert tic.values == {"total": 12.5}
    assert tic.object_id is None


async def test_tic_config(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """The teleinformation configuration is read; lists answer with HTTP 202."""
    fake_ed3.add_json("/api/object/tic", "tic_config.json", status=202)

    config = await client.async_get_tic_config()

    assert config is not None
    assert config.object_id == 1048576
    assert config.name == "TIC N°0"
    assert config.mode == "STANDARD OK"
    assert (config.tariff, config.option) == ("HC", "HC")
    assert config.error_status == "0x0000"
    assert config.corrupted_frames == 919727
    assert config.logger_ids == tuple(range(851968, 851979))


async def test_tic_config_absent(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """No teleinformation object gives no configuration."""
    fake_ed3.add("/api/object/tic", http_response([], 202))
    assert await client.async_get_tic_config() is None

    fake_ed3.add("/api/object/tic", http_response([{"ID_Compteur": "bad"}], 202))
    config = await client.async_get_tic_config()
    assert config is not None
    assert config.logger_ids == ()


async def test_loggers(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Counters are listed with their unit and their kind."""
    fake_ed3.add_json("/api/object/core_logger", "loggers_config.json", status=202)

    loggers = {logger.logger_id: logger for logger in await client.async_get_loggers()}

    assert len(loggers) == 21
    linky = loggers[851968]
    assert (linky.name, linky.position, linky.kind) == ("Linky", 0, LoggerKind.TIC)
    assert linky.unit is LoggerUnit.WATT_HOUR
    assert linky.source_id == 1048576
    assert loggers[851979].kind is LoggerKind.CONSUMPTION
    assert loggers[851979].name == "Tore 1"
    assert loggers[851987].kind is LoggerKind.INJECTION
    assert loggers[851993].kind is LoggerKind.WATER


@pytest.mark.parametrize(
    ("position", "kind"),
    [
        (10, LoggerKind.TIC),
        (18, LoggerKind.CONSUMPTION),
        (20, LoggerKind.PRODUCTION),
        (24, LoggerKind.STORAGE),
        (27, LoggerKind.WATER),
        (29, LoggerKind.GAS),
        (30, LoggerKind.UNKNOWN),
    ],
)
def test_logger_kind(position: int, kind: LoggerKind) -> None:
    """The kind of a counter follows its predefined position."""
    logger = LoggerConfig(logger_id=851968 + position, name=None, source_id=None, unit=None)
    assert logger.kind is kind


async def test_loggers_tolerate_other_shapes(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Entries without identifier are skipped; unknown units are not guessed."""
    fake_ed3.add(
        "/api/object/core_logger",
        http_response(
            [
                {"name": "no id"},
                "junk",
                {"_id": 851993, "unit": 1},
                {"_id": 851994, "unit": 7},
                {"_id": 851995},
            ],
            202,
        ),
    )

    loggers = await client.async_get_loggers()

    assert [(logger.logger_id, logger.unit) for logger in loggers] == [
        (851993, LoggerUnit.LITER),
        (851994, None),
        (851995, None),
    ]


async def test_logger_states(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Counter states are keyed by counter identifier."""
    fake_ed3.add_json(
        "/api/object/core_logger", "loggers_state.json", status=202, option="filter_state"
    )

    states = await client.async_get_logger_states()

    assert len(states) == 21
    grid = states[851979]
    assert grid.logger_id == 851979
    assert grid.index == 3745569
    assert (grid.price_index, grid.average, grid.maximum, grid.minimum) == (0, 3575, 4944, 573)
    assert states[851993].index == 64422000


async def test_logger_states_never_default_to_zero(
    fake_ed3: FakeEd3, client: EcoDevices3Client
) -> None:
    """A missing or invalid index stays unknown."""
    fake_ed3.add(
        "/api/object/core_logger",
        http_response([{"_id": 851979, "index": "oops"}, {"_id": 0, "index": 5}], 202),
        option="filter_state",
    )

    states = await client.async_get_logger_states()

    assert list(states) == [851979]
    assert states[851979].index is None
    assert states[851979].average is None


async def test_tariffs(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Tariffs are keyed by identifier; only a price per kWh has a known unit."""
    fake_ed3.add_json("/api/object/tarif", "tariffs.json", status=202)

    tariffs = await client.async_get_tariffs()

    assert len(tariffs) == 14
    off_peak = tariffs[1114114]
    assert (off_peak.name, off_peak.position, off_peak.value) == ("HC", 2, 1344)
    assert off_peak.unit is TariffUnit.KILO_WATT_HOUR
    assert tariffs[1114124].unit is None


async def test_tariffs_tolerate_other_shapes(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """A tariff without identifier is skipped, an unusable price stays unknown."""
    fake_ed3.add(
        "/api/object/tarif",
        http_response([{"name": "lost"}, {"_id": 1114113, "value": "oops", "tarif": 1}], 202),
    )

    tariffs = await client.async_get_tariffs()

    assert list(tariffs) == [1114113]
    assert tariffs[1114113].value is None
    assert tariffs[1114113].name is None


async def test_daily_log_retries_the_double_response(
    fake_ed3: FakeEd3, client: EcoDevices3Client
) -> None:
    """The unsolicited second response of the device is retried, then read."""
    fake_ed3.add(LOG_PATH, DOUBLE_RESPONSE, DOUBLE_RESPONSE, SINGLE_RESPONSE, option="filter_logs")

    log = await client.async_get_daily_log(851979, DAY)

    assert log.total == pytest.approx(10.671)
    assert len(log.values) == 24
    assert len(log.timestamps) == 24
    assert log.values[0] == pytest.approx(8.539)
    assert all(isinstance(stamp, int) for stamp in log.timestamps)
    assert fake_ed3.paths() == [LOG_PATH] * 3
    assert fake_ed3.requests[0][1] == {
        "option": "filter_logs",
        "debut": str(int(DAY.timestamp())),
        "preset": "jour",
        "mode": "index",
        "unite": "kwh",
        "ApiKey": API_KEY,
    }


async def test_daily_log_in_euros(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """The cost of the day is asked with its own unit."""
    fake_ed3.add(LOG_PATH, SINGLE_RESPONSE, option="filter_logs")

    await client.async_get_daily_log(851979, DAY, euros=True)

    assert fake_ed3.requests[0][1]["unite"] == "euro"


async def test_daily_log_gives_up_after_five_attempts(
    fake_ed3: FakeEd3, client: EcoDevices3Client
) -> None:
    """A device that always fails does not block the caller for ever."""
    fake_ed3.add(LOG_PATH, DOUBLE_RESPONSE, option="filter_logs")

    with pytest.raises(EcoDevices3ResponseError, match="Malformed"):
        await client.async_get_daily_log(851979, DAY)

    assert len(fake_ed3.requests) == 5


@pytest.mark.parametrize(
    "payload",
    [[], [{}], [{"Values": "x", "Timestamp": None}]],
)
async def test_daily_log_other_shapes(
    fake_ed3: FakeEd3, client: EcoDevices3Client, payload: list[Any]
) -> None:
    """An empty answer is an error; missing arrays give an empty log."""
    fake_ed3.add(LOG_PATH, http_response(payload, 202), option="filter_logs")

    if not payload:
        with pytest.raises(EcoDevices3ResponseError, match="no log"):
            await client.async_get_daily_log(851979, DAY)
        return

    log = await client.async_get_daily_log(851979, DAY)
    assert (log.values, log.timestamps, log.total) == ((), (), None)


async def test_other_routes_are_not_retried(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Only the log route is retried on a malformed exchange."""
    fake_ed3.add("/api/object/ed3/0", DOUBLE_RESPONSE)

    with pytest.raises(EcoDevices3ResponseError, match="Malformed"):
        await client.async_get_ed3()

    assert len(fake_ed3.requests) == 1


async def test_x8r(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Relay extensions are read with their unique code."""
    fake_ed3.add_json("/api/ebx/x8r", "x8r.json", status=202)

    extensions = await client.async_get_x8r()

    assert len(extensions) == 1
    extension = extensions[0]
    assert (extension.index, extension.object_id) == (0, 4259840)
    assert (extension.name, extension.code) == ("X8R N°0", "20aa0001")
    assert extension.error_status == "0x0000"
    assert [relay.number for relay in extension.relays] == list(range(1, 9))
    assert extension.relays[0].name == "Relay 1"
    assert all(relay.is_on is False for relay in extension.relays)


async def test_x8r_without_identifier(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Without identifier, the position in the list is used."""
    fake_ed3.add("/api/ebx/x8r", http_response([{}, {"_id": 4259843}], 202))

    extensions = await client.async_get_x8r()

    assert [extension.index for extension in extensions] == [0, 3]
    assert extensions[0].relays == ()


@pytest.mark.parametrize(
    ("on", "action"),
    [(True, "SetOnR"), (False, "SetOffR")],
)
async def test_set_relays(
    fake_ed3: FakeEd3, client: EcoDevices3Client, on: bool, action: str
) -> None:
    """One relay is switched with a dedicated route; the body is not interpreted."""
    ed3_path = f"/api/object/ed3/0/{action}/2"
    x8r_path = f"/api/ebx/x8r/1/{action}/8"
    fake_ed3.add(ed3_path, http_response(b"done"))
    fake_ed3.add(x8r_path, http_response(b"", 202))

    await client.async_set_relay(2, on)
    await client.async_set_x8r_relay(1, 8, on)

    assert fake_ed3.requests == [(ed3_path, {"ApiKey": API_KEY}), (x8r_path, {"ApiKey": API_KEY})]


async def test_relay_numbers_start_at_one(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """An invalid relay number is refused before any request."""
    with pytest.raises(ValueError, match="start at 1"):
        await client.async_set_relay(0, on=True)
    with pytest.raises(ValueError, match="start at 1"):
        await client.async_set_x8r_relay(0, 0, on=False)

    assert fake_ed3.requests == []


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_api_key(fake_ed3: FakeEd3, client: EcoDevices3Client, status: int) -> None:
    """A refused API key has its own error."""
    raw = http_response({"Status": "Need AuthToken"}, 401).replace(b" 401 ", f" {status} ".encode())
    fake_ed3.add("/api/system/info", raw)

    with pytest.raises(EcoDevices3AuthError):
        await client.async_get_system_info()


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (http_response({"Status": "Not found"}, 404), "HTTP status 404"),
        (http_response({}, 500), "HTTP status 500"),
        (http_response(b"{not json"), "not valid JSON"),
        (http_response(b""), "not valid JSON"),
        (http_response(b"\xff\xfe"), "not valid JSON"),
        (http_response([1, 2]), "JSON object was expected"),
    ],
)
async def test_unusable_responses(
    fake_ed3: FakeEd3, client: EcoDevices3Client, raw: bytes, message: str
) -> None:
    """Unexpected statuses, invalid JSON and wrong shapes are response errors."""
    fake_ed3.add("/api/system/info", raw)

    with pytest.raises(EcoDevices3ResponseError, match=message):
        await client.async_get_system_info()


async def test_array_expected(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """A route returning a list rejects another shape."""
    fake_ed3.add("/api/object/core_logger", http_response({"_id": 1}))

    with pytest.raises(EcoDevices3ResponseError, match="JSON array was expected"):
        await client.async_get_loggers()


async def test_timeout(fake_ed3: FakeEd3, session: aiohttp.ClientSession) -> None:
    """A device that does not answer is a connection error."""
    fake_ed3.add("/api/system/info", None)
    client = EcoDevices3Client(
        session, "127.0.0.1", API_KEY, port=fake_ed3.port, request_timeout=0.2
    )

    with pytest.raises(EcoDevices3ConnectionError, match="Timeout"):
        await client.async_get_system_info()


async def test_unreachable(fake_ed3: FakeEd3, session: aiohttp.ClientSession) -> None:
    """A port nobody listens on is a connection error."""
    server = await asyncio.start_server(fake_ed3.handle, "127.0.0.1", 0)
    closed_port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    client = EcoDevices3Client(session, "127.0.0.1", API_KEY, port=closed_port, request_timeout=5)

    with pytest.raises(EcoDevices3ConnectionError, match="Cannot reach") as caught:
        await client.async_get_system_info()

    assert API_KEY not in str(caught.value)
    assert fake_ed3.requests == []


@pytest.mark.parametrize(
    "raw",
    [
        http_response({"Status": "Need AuthToken"}, 401),
        http_response({}, 500),
        http_response(b"{not json"),
        DOUBLE_RESPONSE,
        None,
    ],
)
async def test_errors_never_expose_the_api_key(
    fake_ed3: FakeEd3, session: aiohttp.ClientSession, raw: bytes | None
) -> None:
    """Neither the message nor the chained exceptions contain the API key."""
    fake_ed3.add("/api/object/ed3/0", raw)
    client = EcoDevices3Client(
        session, "127.0.0.1", API_KEY, port=fake_ed3.port, request_timeout=0.2
    )

    with pytest.raises(EcoDevices3Error) as caught:
        await client.async_get_ed3()

    assert API_KEY not in str(caught.value)
    assert API_KEY not in repr(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None or caught.value.__suppress_context__


def test_fixtures_hold_no_personal_data() -> None:
    """Published samples carry a neutral MAC address and meter identifiers."""
    assert fixture_json("system_info.json")["macAdress"] == "00-04-A3-00-00-01"
    tic = fixture_json("tic_state.json")
    assert (tic["ADSC"], tic["PRM"]) == ("000000000000", 0)


async def test_weather(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """The weather of the dashboard is read without the place it is for."""
    fake_ed3.add_json("/api/plugin/weather", "weather.json")

    weather = await client.async_get_weather()

    assert weather == Weather(
        temperature=4.0, humidity=95, pressure=1004, wind_speed=3.1, clouds=100
    )


async def test_weather_turned_off(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """A device whose weather is turned off has none."""
    fake_ed3.add("/api/plugin/weather", http_response({"bEnable": False, "temperature": 0}))

    assert await client.async_get_weather() is None


async def test_pushes(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Push objects are read without the path they call nor their credentials."""
    fake_ed3.add_json("/api/object/push", "pushes.json", status=202)

    pushes = await client.async_get_pushes()

    assert [push.object_id for push in pushes] == [1179648, 1179649]
    first, second = pushes
    assert (first.name, first.address, first.port, first.method) == (
        "Home Assistant",
        "192.0.2.10",
        8123,
        "GET",
    )
    assert (second.name, second.address, second.port) == ("Push N°1", None, 80)


async def test_scenes_and_rules(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """Scenes and rules are read without their unused slots."""
    fake_ed3.add_json("/api/rule-engine/scene", "scenes.json", status=202)
    fake_ed3.add_json("/api/rule-engine/rule", "rules.json", status=202)

    scenes = await client.async_get_scenes()
    rules = await client.async_get_rules()

    assert [(scene.name, scene.rule_ids) for scene in scenes] == [
        ("Watering", (10616832,)),
        ("Webhook", (10616833, 10616834)),
    ]
    assert all(scene.is_enabled for scene in scenes)
    assert [(rule.object_id, rule.inputs, rule.outputs) for rule in rules] == [
        (10616832, (), ()),
        (10616833, (159383584,), (1, 150994944)),
        (10616834, (1, 159383584), (1, 150994944)),
    ]
    assert rules[1].is_enabled is True


async def test_scenario_objects_tolerate_other_shapes(
    fake_ed3: FakeEd3, client: EcoDevices3Client
) -> None:
    """Objects without identifier are left out; missing lists are empty."""
    fake_ed3.add("/api/object/push", http_response([{"name": "No identifier"}, 5], 202))
    fake_ed3.add(
        "/api/rule-engine/scene",
        http_response([{"_id": 10551296, "ruleList": "none"}, {"name": "No identifier"}], 202),
    )
    fake_ed3.add(
        "/api/rule-engine/rule",
        http_response([{"_id": 10616832, "inputList": [1, "x", 7], "outputList": [0, 0]}, {}], 202),
    )

    assert await client.async_get_pushes() == ()
    scenes = await client.async_get_scenes()
    rules = await client.async_get_rules()

    assert [(scene.object_id, scene.name, scene.rule_ids) for scene in scenes] == [
        (10551296, None, ())
    ]
    assert [(rule.inputs, rule.outputs, rule.is_enabled) for rule in rules] == [((1, 7), (), None)]


async def test_scenario_writes(fake_ed3: FakeEd3, client: EcoDevices3Client) -> None:
    """A push is set, scenes and rules are created, filled and deleted."""
    fake_ed3.add("/api/object/push/1179649", http_response({"_id": 1179649}))
    fake_ed3.add("/api/rule-engine/scene", http_response({"_id": 10551300}, 201))
    fake_ed3.add("/api/rule-engine/rule", http_response({"_id": 10616850}, 201))
    fake_ed3.add(
        "/api/rule-engine/scene/10551300", http_response({"_id": 10551300}), option="filter_id"
    )
    fake_ed3.add("/api/rule-engine/scene/10551300", http_response(b""))
    fake_ed3.add(
        "/api/object/push/1179649",
        http_response({"_id": 1179649, "Uri": "/api/webhook/x", "Body": ""}),
        option="filter_state",
    )
    fake_ed3.add("/api/rule-engine/rule/10616850", http_response(b""))

    await client.async_set_push(1179649, address="192.0.2.20", port=8123, uri="/api/webhook/x")
    assert await client.async_create_scene("Home Assistant") == 10551300
    assert await client.async_create_rule("HA r1 off", (1, 159383584), (1, 150994945)) == 10616850
    await client.async_set_scene_rules(10551300, [10616850])
    await client.async_delete_rule(10616850)
    await client.async_delete_scene(10551300)

    assert fake_ed3.writes == [
        (
            "PUT",
            "/api/object/push/1179649",
            {"addressIP": "192.0.2.20", "port": 8123, "Uri": "/api/webhook/x"},
        ),
        ("POST", "/api/rule-engine/scene", {"name": "Home Assistant"}),
        (
            "POST",
            "/api/rule-engine/rule",
            {
                "name": "HA r1 off",
                "inputList": [1, 159383584],
                "outputList": [1, 150994945, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
                "ioEnable": True,
            },
        ),
        ("PUT", "/api/rule-engine/scene/10551300", {"ruleList": [10616850, *([0] * 11)]}),
        ("DELETE", "/api/rule-engine/rule/10616850", None),
        ("DELETE", "/api/rule-engine/scene/10551300", None),
    ]
    assert await client.async_get_push_request(1179649) == "/api/webhook/x"
    assert fake_ed3.requests[3] == (
        "/api/rule-engine/scene/10551300",
        {"option": "filter_id", "ApiKey": API_KEY},
    )


async def test_created_object_without_identifier(
    fake_ed3: FakeEd3, client: EcoDevices3Client
) -> None:
    """A creation the device does not name is an error; too many rules are refused."""
    fake_ed3.add("/api/rule-engine/scene", http_response({"name": "x"}, 201))

    with pytest.raises(EcoDevices3ResponseError, match="did not name"):
        await client.async_create_scene("x")
    with pytest.raises(ValueError, match="At most 12"):
        await client.async_set_scene_rules(1, list(range(13)))


async def test_requests_are_traced_without_secrets(
    client: EcoDevices3Client, fake_ed3: FakeEd3, caplog: pytest.LogCaptureFixture
) -> None:
    """In debug every reading and change is written, never the key nor the webhook."""
    caplog.set_level("DEBUG", logger="custom_components.gce_ecodevices3.api")
    fake_ed3.add("/api/object/push/1179649", http_response({"_id": 1179649}))
    fake_ed3.add("/api/rule-engine/scene", http_response([]))

    await client.async_set_push(1179649, address="192.0.2.20", port=8123, uri="/api/webhook/x")
    await client.async_get_scenes()

    assert "PUT /api/object/push/1179649" in caplog.text
    assert "'addressIP': '192.0.2.20'" in caplog.text
    assert "'Uri': '***'" in caplog.text
    assert "GET /api/rule-engine/scene {} None: HTTP 200" in caplog.text
    assert "/api/webhook/x" not in caplog.text
    assert API_KEY not in caplog.text

"""Exercise platform loading and laundry state on the target HA runtime."""

import asyncio
import importlib
import json
import logging
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

from homeassistant import loader
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from pyhon.appliance import HonAppliance
from pyhon.attributes import HonAttribute
from pyhon.connection.mqtt import MQTTClient

from custom_components.hon.binary_sensor import BINARY_SENSORS, HonBinarySensorEntity
from custom_components.hon.sensor import SENSORS, HonSensorEntity
from custom_components.hon.switch import SWITCHES, HonControlSwitchEntity
from custom_components.hon.const import DOMAIN, PLATFORMS
from custom_components.hon.recovery import HonStateRecovery


@pytest.mark.asyncio
async def test_platform_imports_on_target_home_assistant(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    loader.async_setup(hass)
    component = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
    manifest = json.loads((component / "manifest.json").read_text(encoding="utf-8"))
    integration = loader.Integration(hass, "custom_components.hon", component, manifest)
    hass.data[loader.DATA_CUSTOM_COMPONENTS] = {DOMAIN: integration}
    hass.data[loader.DATA_INTEGRATIONS][DOMAIN] = integration
    try:
        for platform in PLATFORMS:
            module = importlib.import_module(f"custom_components.hon.{platform}")
            assert callable(module.async_setup_entry)
    finally:
        await hass.async_stop()


def description(descriptions, key):
    return next(item for item in descriptions if item.key == key)


@pytest.fixture(name="laundry_runtime", params=["WM", "TD", "WD"])
async def fixture_laundry_runtime(hass, request):
    """Fake transport with real HA entities and the fork recovery component."""
    device = await HonAppliance(
        None,
        {
            "applianceTypeName": request.param,
            "macAddress": "00-11-22-33-44-55",
            "topics": {
                "subscribe": ["fixture/appliancestatus", "fixture/disconnected"]
            },
        },
    ).create()
    device.attributes["parameters"] = {
        key: HonAttribute(value)
        for key, value in {
            "machMode": "2",
            "prCode": "0",
            "doorStatus": "1",
            "remoteCtrValid": "1",
        }.items()
    }
    device.attributes["activity"] = {"cycle": "running snapshot"}
    device.connection = True
    device.refresh_derived_attributes()
    hon = SimpleNamespace(api=Mock(), appliances=[device], notify=Mock())
    recovery = HonStateRecovery(hon)
    coordinator = DataUpdateCoordinator(
        hass, logging.getLogger(__name__), name="test", config_entry=None
    )
    coordinator.async_set_updated_data({})
    hass.data[DOMAIN] = {
        "fixture": {"hon": hon, "recovery": recovery, "coordinator": coordinator}
    }
    entry = SimpleNamespace(unique_id="fixture")
    active = HonControlSwitchEntity(
        hass,
        entry,
        device,
        description(SWITCHES[request.param], "active"),
    )
    status = HonSensorEntity(
        hass,
        entry,
        device,
        description(SENSORS[request.param], "machMode"),
    )
    connection = HonBinarySensorEntity(
        hass,
        entry,
        device,
        description(BINARY_SENSORS[request.param], "attributes.lastConnEvent.category"),
    )
    remote = HonBinarySensorEntity(
        hass,
        entry,
        device,
        description(BINARY_SENSORS[request.param], "remoteCtrValid"),
    )
    mqtt = MQTTClient(hon, "offline-fixture")
    with (
        patch.object(mqtt, "_start", AsyncMock()),
        patch.object(mqtt, "start_watchdog", AsyncMock()),
    ):
        await mqtt.create()
    try:
        yield SimpleNamespace(
            device=device,
            recovery=recovery,
            active=active,
            status=status,
            connection=connection,
            remote=remote,
            receive=getattr(mqtt, "_on_publish_received"),
            refresh_status=getattr(status, "_handle_coordinator_update"),
        )
    finally:
        await recovery.close()
        await mqtt.close()


async def deliver(runtime, topic, payload):
    runtime.receive(
        SimpleNamespace(
            publish_packet=SimpleNamespace(
                topic=topic, payload=json.dumps(payload).encode()
            )
        )
    )
    await asyncio.sleep(0)


async def test_laundry_entities_follow_completion_and_disconnect(laundry_runtime):
    runtime = laundry_runtime
    assert runtime.active.is_on is True
    assert runtime.active.available is True
    await deliver(
        runtime,
        "fixture/appliancestatus",
        {"parameters": [{"parName": "machMode", "parNewVal": "1"}]},
    )
    runtime.refresh_status(update=False)
    assert runtime.active.is_on is False
    assert runtime.status.native_value == "ready"
    runtime.recovery.available[runtime.device.unique_id] = False
    assert runtime.active.available is False
    assert runtime.status.available is False
    runtime.recovery.available[runtime.device.unique_id] = True
    assert runtime.active.available is True
    await deliver(runtime, "fixture/disconnected", {})
    assert runtime.active.available is False
    assert runtime.connection.is_on is False


async def test_laundry_identities_remote_control_and_cycle_modes(laundry_runtime):
    runtime = laundry_runtime
    assert runtime.active.unique_id == "00-11-22-33-44-55active"
    assert runtime.status.unique_id == "00-11-22-33-44-55machMode"
    assert runtime.connection.unique_id == (
        "00-11-22-33-44-55attributes.lastConnEvent.category"
    )
    assert runtime.remote.unique_id == "00-11-22-33-44-55remoteCtrValid"
    for enabled in ("0", "1"):
        runtime.device.attributes["parameters"]["remoteCtrValid"] = HonAttribute(
            enabled
        )
        assert runtime.remote.is_on is (enabled == "1")
        assert runtime.connection.is_on is True
        assert runtime.active.available is (enabled == "1")
    for mode in (1, 2, 3, 4, 5, 7, 9):
        await deliver(
            runtime,
            "fixture/appliancestatus",
            {"parameters": [{"parName": "machMode", "parNewVal": str(mode)}]},
        )
        assert runtime.active.is_on is (mode in (2, 3, 4, 5, 9))

"""Regression coverage for independent REST recovery and unload cleanup."""

import asyncio
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohttp import ClientConnectionError, ClientConnectorError
from pyhon.appliance import HonAppliance
from pyhon.exceptions import HonConnectionError, HonInvalidCredentialsError

from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntries
from homeassistant.helpers import frame
from homeassistant.exceptions import ConfigEntryNotReady
from custom_components.hon import async_setup_entry, async_unload_entry
from custom_components.hon.const import DOMAIN
from custom_components.hon.recovery import HonStateRecovery


def device(name, error=None):
    return SimpleNamespace(unique_id=name, update=AsyncMock(side_effect=error))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        ClientConnectorError(
            SimpleNamespace(host="api-iot.he.services", port=443, ssl=True),
            socket.gaierror("Timeout while contacting DNS servers"),
        ),
        ClientConnectionError("Connection lost"),
        TimeoutError(),
        HonConnectionError("ClientConnectorError"),
    ],
)
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_startup_network_failure_requests_retry_without_partial_setup(
    tmp_path, error, cleanup_fails
):
    hass = HomeAssistant(str(tmp_path))
    entry = SimpleNamespace(
        unique_id="account",
        data={"email": "test@example.invalid", "password": "fake"},
        async_on_unload=Mock(),
    )
    client = SimpleNamespace(
        create=AsyncMock(side_effect=error),
        close=AsyncMock(side_effect=RuntimeError() if cleanup_fails else None),
    )
    try:
        with (
            patch("custom_components.hon.Hon", return_value=client) as factory,
            patch(
                "custom_components.hon.aiohttp_client.async_get_clientsession",
                return_value=Mock(),
            ),
            patch("custom_components.hon.async_track_time_interval") as timer,
        ):
            with pytest.raises(ConfigEntryNotReady) as raised:
                await async_setup_entry(hass, entry)
            assert raised.value.__cause__ is error
            assert "refresh_token" not in factory.call_args.kwargs
            client.close.assert_awaited_once()
            timer.assert_not_called()
            entry.async_on_unload.assert_not_called()
            assert DOMAIN not in hass.data
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_failed_appliance_does_not_prevent_other_refresh_or_recovery():
    dryer, washer = device("dryer", OSError()), device("washer")
    recovery = HonStateRecovery(SimpleNamespace(appliances=[dryer, washer]))
    assert await recovery.refresh() == {"dryer": False, "washer": True}
    washer.update.assert_awaited_once_with(force=True)
    dryer.update.side_effect = None
    assert await recovery.refresh() == {"dryer": True, "washer": True}


@pytest.mark.asyncio
async def test_timeout_and_close_do_not_leave_refresh_tasks():
    async def stalled(**kwargs):
        await asyncio.sleep(100)

    dryer, washer = device("dryer", stalled), device("washer")
    recovery = HonStateRecovery(
        SimpleNamespace(appliances=[dryer, washer]), timeout=0.01
    )
    assert await recovery.refresh() == {"dryer": False, "washer": True}
    recovery.timeout = 100
    task = asyncio.create_task(recovery.refresh())
    await asyncio.sleep(0)
    await recovery.close()
    assert task.cancelled()
    before = dryer.update.await_count
    await recovery.refresh()
    assert dryer.update.await_count == before


@pytest.mark.asyncio
async def test_pushes_do_not_postpone_poll_and_unload_closes_client(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    if setup_frame := getattr(frame, "async_setup", None):
        setup_frame(hass)
    entry = SimpleNamespace(
        unique_id="account",
        data={"email": "test@example.invalid", "password": "fake"},
        async_on_unload=Mock(),
    )
    hon = SimpleNamespace(
        appliances=[device("dryer"), device("washer")],
        api=SimpleNamespace(auth=SimpleNamespace(refresh_token="fake")),
        subscribe_updates=Mock(),
        close=AsyncMock(),
    )
    factory = Mock(return_value=SimpleNamespace(create=AsyncMock(return_value=hon)))
    cancel_timer = Mock()
    try:
        with (
            patch("custom_components.hon.wine_cellar.async_prepare_devices"),
            patch("custom_components.hon.Hon", factory),
            patch(
                "custom_components.hon.aiohttp_client.async_get_clientsession",
                return_value=Mock(),
            ),
            patch(
                "custom_components.hon.async_track_time_interval",
                return_value=cancel_timer,
            ) as timer,
            patch.object(hass.config_entries, "async_update_entry"),
            patch.object(
                hass.config_entries, "async_forward_entry_setups", new=AsyncMock()
            ),
            patch.object(
                hass.config_entries,
                "async_unload_platforms",
                new=AsyncMock(return_value=True),
            ),
        ):
            assert await async_setup_entry(hass, entry)
            tick = timer.call_args.args[1]
            assert timer.call_args.args[2].total_seconds() == 300
            push = hon.subscribe_updates.call_args.args[0]
            for _ in range(50):
                push(None)
            await asyncio.sleep(0)
            timer.assert_called_once()
            await tick(None)
            for appliance in hon.appliances:
                appliance.update.assert_awaited_once_with(force=True)
            assert await async_unload_entry(hass, entry)
            cancel_timer.assert_called_once()
            hon.close.assert_awaited_once()
            hon.subscribe_updates.assert_called_with(None)
            assert DOMAIN not in hass.data
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_cancelled_startup_closes_incomplete_client(hass):
    client = SimpleNamespace(
        create=AsyncMock(side_effect=asyncio.CancelledError()), close=AsyncMock()
    )
    entry = SimpleNamespace(data={"email": "fake@example.invalid", "password": "fake"})
    with patch("custom_components.hon.Hon", return_value=client):
        with pytest.raises(asyncio.CancelledError):
            await async_setup_entry(hass, entry)
    client.close.assert_awaited_once()
    assert DOMAIN not in hass.data


@pytest.mark.asyncio
@pytest.mark.parametrize("close_fails", [False, True])
async def test_platform_failure_cancels_timer_and_removes_runtime(hass, close_fails):
    entry = SimpleNamespace(
        unique_id="fixture",
        data={"email": "fake@example.invalid", "password": "fake"},
        async_on_unload=Mock(),
    )
    hon = SimpleNamespace(
        appliances=[],
        api=SimpleNamespace(auth=SimpleNamespace(refresh_token="fake")),
        subscribe_updates=Mock(),
        close=AsyncMock(
            side_effect=RuntimeError("close failed") if close_fails else None
        ),
    )
    cancel = Mock()
    factory = Mock(return_value=SimpleNamespace(create=AsyncMock(return_value=hon)))
    with (
        patch("custom_components.hon.Hon", factory),
        patch("custom_components.hon.async_track_time_interval", return_value=cancel),
        patch.object(hass.config_entries, "async_update_entry"),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            AsyncMock(side_effect=RuntimeError("platform failed")),
        ),
    ):
        with pytest.raises(RuntimeError, match="platform failed"):
            await async_setup_entry(hass, entry)
    cancel.assert_called_once()
    hon.subscribe_updates.assert_called_with(None)
    hon.close.assert_awaited_once()
    assert "fixture" not in hass.data.get(DOMAIN, {})


@pytest.mark.asyncio
async def test_repeated_failures_warn_once_and_log_recovery(caplog):
    dryer = device("dryer", OSError())
    dryer.nick_name = "Dryer"
    recovery = HonStateRecovery(SimpleNamespace(appliances=[dryer]))
    caplog.set_level("DEBUG", logger="custom_components.hon.recovery")
    await recovery.refresh()
    await recovery.refresh()
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert [r.getMessage() for r in warnings] == [
        "State refresh failed for Dryer: OSError"
    ]
    dryer.update.side_effect = None
    await recovery.refresh()
    assert caplog.records[-1].getMessage() == "State refresh recovered for Dryer"
    assert caplog.records[-1].levelname == "INFO"


@pytest.mark.asyncio
async def test_invalid_credentials_are_not_retried_as_network_failure(hass):
    error = HonInvalidCredentialsError("Invalid email or password")
    client = SimpleNamespace(create=AsyncMock(side_effect=error), close=AsyncMock())
    entry = SimpleNamespace(
        unique_id="account", data={"email": "test@example.invalid", "password": "fake"}
    )
    with patch("custom_components.hon.Hon", return_value=client):
        with pytest.raises(HonInvalidCredentialsError):
            await async_setup_entry(hass, entry)
    client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_null_cloud_connection_event_does_not_make_appliance_unavailable():
    api = SimpleNamespace(
        load_attributes=AsyncMock(
            return_value={
                "lastConnEvent": None,
                "shadow": {"parameters": {"machMode": {"parNewVal": "7"}}},
            }
        )
    )
    washer = await HonAppliance(api, {"applianceTypeName": "WM"}).create()
    washer.connection = True
    recovery = HonStateRecovery(SimpleNamespace(appliances=[washer]))
    assert await recovery.refresh() == {washer.unique_id: True}
    assert washer.connection is True
    assert washer.get("machMode") == 7
    assert washer.get("active") is False

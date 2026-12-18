from __future__ import annotations

import logging
import asyncio
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Any

import awscrt
import voluptuous as vol
from aiohttp import ClientConnectionError
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.exceptions import ConfigEntryNotReady, ConfigEntryError
from homeassistant.helpers import config_validation as cv, aiohttp_client
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers import issue_registry as ir

from .const import (
    DOMAIN,
    PLATFORMS,
    MOBILE_ID,
    CONF_REFRESH_TOKEN,
    CONF_INTEGRATION,
    INTEGRATION,
)
from .recovery import HonStateRecovery

_LOGGER = logging.getLogger(__name__)

# A failed pyhon import is raised from async_setup_entry, so that the awscrt
# version check runs first: with the old awscrt still loaded, importing the
# new awscrt.mqtt5 fails already here.
_pyhon_import_error: ImportError | None = None
try:
    from pyhon import Hon
    from pyhon.exceptions import HonConnectionError

    from . import wine_cellar
except ImportError as err:
    _pyhon_import_error = err

# pyhon logs every record twice; the HA log gets only the anonymized pyhon_ha copy.
# The NullHandler stops Python's last-resort handler printing raw records to stderr.
logging.getLogger("pyhon").addHandler(logging.NullHandler())
logging.getLogger("pyhon").propagate = False
logging.getLogger("pyhon_ha").propagate = True

HON_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): cv.string,
        vol.Required(CONF_PASSWORD): cv.string,
    }
)

CONFIG_SCHEMA = vol.Schema(
    {DOMAIN: vol.Schema(vol.All(cv.ensure_list, [HON_SCHEMA]))},
    extra=vol.ALLOW_EXTRA,
)


ISSUE_RESTART_REQUIRED = "restart_required"


async def check_awscrt_version(hass: HomeAssistant) -> None:
    # HA upgrades awscrt when installing pyhon after another integration
    # (e.g. cloud via botocore) has already loaded the old binary
    loaded = awscrt.__version__
    installed = await hass.async_add_executor_job(version, "awscrt")
    if loaded == installed:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_RESTART_REQUIRED)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_RESTART_REQUIRED,
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_RESTART_REQUIRED,
        translation_placeholders={"loaded": loaded, "installed": installed},
    )
    raise ConfigEntryError(
        f"awscrt {installed} was installed while {loaded} was already loaded, "
        "restart Home Assistant"
    )


async def _async_close_failed_client(client: Hon) -> None:
    try:
        await client.close()
    except Exception:  # pylint: disable=broad-exception-caught
        # Retain the original setup error after attempting best-effort cleanup.
        _LOGGER.debug("Could not close hOn client after failed setup", exc_info=True)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await check_awscrt_version(hass)
    if _pyhon_import_error is not None:
        raise _pyhon_import_error
    session = aiohttp_client.async_get_clientsession(hass)
    if (config_dir := hass.config.config_dir) is None:
        raise ValueError("Missing Config Dir")
    client = Hon(
        email=entry.data[CONF_EMAIL],
        password=entry.data[CONF_PASSWORD],
        mobile_id=MOBILE_ID,
        session=session,
        test_data_path=Path(config_dir),
        refresh_token=entry.data.get(CONF_REFRESH_TOKEN, ""),
    )
    try:
        hon = await client.create()
    except (ClientConnectionError, TimeoutError, HonConnectionError) as err:
        # DNS and other temporary transport failures can happen before the
        # recovery coordinator exists. Let HA retry setup with its own backoff.
        await _async_close_failed_client(client)
        raise ConfigEntryNotReady(
            "Cannot connect to Haier; check DNS/network connectivity. "
            "Home Assistant will retry automatically."
        ) from err
    except BaseException:
        # Cancellation and non-network setup failures must also release MQTT/API.
        await _async_close_failed_client(client)
        raise

    # Save the new refresh token
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_REFRESH_TOKEN: hon.api.auth.refresh_token,
            CONF_INTEGRATION: INTEGRATION,
        },
    )

    recovery = HonStateRecovery(hon)
    coordinator: DataUpdateCoordinator[dict[str, bool]] = DataUpdateCoordinator(
        hass, _LOGGER, name=DOMAIN, update_method=recovery.refresh
    )
    coordinator.async_set_updated_data(recovery.available.copy())

    def publish_update(_data: Any) -> None:
        # Pushes notify entity listeners, but do not turn a failed REST refresh
        # into a successful one or postpone the fallback timer.
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is hass.loop:
            coordinator.async_update_listeners()
        else:
            hass.loop.call_soon_threadsafe(coordinator.async_update_listeners)

    hon.subscribe_updates(publish_update)

    async def refresh_state(_now: Any) -> None:
        await coordinator.async_refresh()

    # Keep this timer independent of async_set_updated_data calls made by other
    # appliances and UI pickers. A busy washer must not starve a quiet dryer.
    cancel_refresh = async_track_time_interval(
        hass, refresh_state, timedelta(minutes=5)
    )
    entry.async_on_unload(cancel_refresh)

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.unique_id] = {
        "hon": hon,
        "coordinator": coordinator,
        "recovery": recovery,
        "cancel_refresh": cancel_refresh,
    }

    try:
        wine_cellar.async_prepare_devices(hass, entry, hon.appliances)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        cancel_refresh()
        hass.data[DOMAIN].pop(entry.unique_id, None)
        hon.subscribe_updates(None)
        try:
            await recovery.close()
        finally:
            # A cleanup failure must not replace the error that stopped setup.
            await _async_close_failed_client(hon)
        raise

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    refresh_token = hass.data[DOMAIN][entry.unique_id]["hon"].api.auth.refresh_token

    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_REFRESH_TOKEN: refresh_token}
    )
    unload = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload:
        runtime = hass.data[DOMAIN].pop(entry.unique_id)
        runtime["cancel_refresh"]()
        await runtime["recovery"].close()
        hon = runtime["hon"]
        hon.subscribe_updates(None)
        await hon.close()
        if not hass.data[DOMAIN]:
            hass.data.pop(DOMAIN, None)
    return unload

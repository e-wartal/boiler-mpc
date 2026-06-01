from __future__ import annotations

import logging
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers.event import async_call_later, async_track_point_in_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import DOMAIN, PLATFORMS, DEFAULT_SCAN_INTERVAL
from .mpc import BoilerMpcController

_LOGGER = logging.getLogger(__name__)


def _next_aligned_update_time(interval_seconds: int) -> datetime:
    """Return the next wall-clock aligned update time.

    Example for 300 seconds: 12:00, 12:05, 12:10, 12:15...

    The next refresh is kept at least 60 seconds in the future. This avoids
    scheduling an aligned refresh a few seconds after startup/reload, which can
    happen when Home Assistant finishes loading just before a 5-minute boundary.
    """
    interval_seconds = max(1, int(interval_seconds))
    min_delay_seconds = 60
    now = dt_util.now()
    earliest = now + timedelta(seconds=min_delay_seconds)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed_seconds = int((now - midnight).total_seconds())
    next_elapsed = ((elapsed_seconds // interval_seconds) + 1) * interval_seconds
    next_run = midnight + timedelta(seconds=next_elapsed)

    while next_run < earliest:
        next_run += timedelta(seconds=interval_seconds)

    return next_run


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    async def handle_force_update(call: ServiceCall) -> None:
        for item in hass.data.get(DOMAIN, {}).values():
            await item["coordinator"].async_request_refresh()

    async def handle_enable(call: ServiceCall) -> None:
        for item in hass.data.get(DOMAIN, {}).values():
            item["controller"].enabled = True
            await item["coordinator"].async_request_refresh()

    async def handle_disable(call: ServiceCall) -> None:
        for item in hass.data.get(DOMAIN, {}).values():
            item["controller"].enabled = False
            await item["coordinator"].async_request_refresh()

    hass.services.async_register(DOMAIN, "force_update", handle_force_update)
    hass.services.async_register(DOMAIN, "enable", handle_enable)
    hass.services.async_register(DOMAIN, "disable", handle_disable)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    controller = BoilerMpcController(hass, entry)
    sample_seconds = int(entry.options.get("sample_seconds", DEFAULT_SCAN_INTERVAL))

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=DOMAIN,
        update_method=controller.async_update,
        update_interval=None,
    )

    async def _aligned_refresh(now: datetime) -> None:
        await coordinator.async_request_refresh()
        _schedule_next_aligned_refresh()

    @callback
    def _schedule_next_aligned_refresh() -> None:
        next_run = _next_aligned_update_time(sample_seconds)
        remove_listener = async_track_point_in_time(hass, _aligned_refresh, next_run)
        entry.async_on_unload(remove_listener)

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "controller": controller,
        "coordinator": coordinator,
    }

    _schedule_next_aligned_refresh()
    _schedule_startup_refreshes(hass, entry, coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_update_options))
    return True


def _schedule_startup_refreshes(hass: HomeAssistant, entry: ConfigEntry, coordinator: DataUpdateCoordinator) -> None:
    """Refresh after startup grace without changing the normal aligned schedule."""
    grace_seconds = max(0, int(entry.options.get("startup_grace_seconds", 60)))
    if grace_seconds <= 0:
        return

    retry_offsets = [0, 10, 20, 30, 60, 90, 120]

    async def _request_startup_refresh() -> None:
        if entry.entry_id not in hass.data.get(DOMAIN, {}):
            return
        await coordinator.async_request_refresh()

    def _schedule_refresh(_now) -> None:
        hass.async_create_task(_request_startup_refresh())

    for offset in retry_offsets:
        entry.async_on_unload(
            async_call_later(hass, grace_seconds + offset, _schedule_refresh)
        )


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok

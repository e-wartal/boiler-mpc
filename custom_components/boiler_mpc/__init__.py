from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, PLATFORMS, DEFAULT_SCAN_INTERVAL
from .mpc import BoilerMpcController

_LOGGER = logging.getLogger(__name__)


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

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=DOMAIN,
        update_method=controller.async_update,
        update_interval=timedelta(seconds=entry.options.get("sample_seconds", DEFAULT_SCAN_INTERVAL)),
    )

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "controller": controller,
        "coordinator": coordinator,
    }

    _schedule_startup_refreshes(hass, entry, coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_update_options))
    return True


def _schedule_startup_refreshes(hass: HomeAssistant, entry: ConfigEntry, coordinator: DataUpdateCoordinator) -> None:
    """Refresh immediately after startup grace instead of waiting for the normal scan interval.

    The normal production update interval is often 300 seconds. Without this
    helper, a 60 second startup grace can become up to a 6 minute wait after
    Home Assistant restarts. We refresh when the grace period ends, then retry
    a few times because MQTT/Zigbee entities can still be loading.
    """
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

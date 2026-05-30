from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    controller = hass.data[DOMAIN][entry.entry_id]["controller"]
    async_add_entities([BoilerMpcEnableSwitch(coordinator, controller, entry)])


class BoilerMpcEnableSwitch(CoordinatorEntity, SwitchEntity):
    _attr_icon = "mdi:robot"

    def __init__(self, coordinator, controller, entry):
        super().__init__(coordinator)
        self.controller = controller
        self._attr_name = "Boiler MPC Controller Enabled"
        self._attr_unique_id = f"{entry.entry_id}_enabled"

    @property
    def is_on(self):
        return bool(self.controller.enabled)

    async def async_turn_on(self, **kwargs):
        self.controller.enabled = True
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs):
        self.controller.enabled = False
        await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

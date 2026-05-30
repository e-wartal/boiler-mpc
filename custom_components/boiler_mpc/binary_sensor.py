from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    entities = [BoilerMpcHeatDemandBinarySensor(coordinator, entry)]
    for room in entry.options.get("rooms", []):
        entities.append(BoilerMpcRoomDemandBinarySensor(coordinator, entry, room["name"]))
        entities.append(BoilerMpcRoomTooHotBinarySensor(coordinator, entry, room["name"]))
    async_add_entities(entities)


class BoilerMpcHeatDemandBinarySensor(CoordinatorEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.HEAT

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_name = "Boiler MPC Heat Demand"
        self._attr_unique_id = f"{entry.entry_id}_heat_demand"

    @property
    def is_on(self):
        return bool(self.coordinator.data.get("active_demands"))

    @property
    def extra_state_attributes(self):
        return {
            "active_demands": self.coordinator.data.get("active_demands", []),
            "reason": self.coordinator.data.get("reason"),
        }


class BoilerMpcRoomDemandBinarySensor(CoordinatorEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.HEAT

    def __init__(self, coordinator, entry, room_name: str):
        super().__init__(coordinator)
        self.room_name = room_name
        self._attr_name = f"Boiler MPC {room_name} Demand"
        self._attr_unique_id = f"{entry.entry_id}_{room_name}_demand"

    @property
    def is_on(self):
        room = self._room()
        return bool(room and room.get("heat_demand"))

    @property
    def extra_state_attributes(self):
        return self._room() or {}

    def _room(self):
        for room in self.coordinator.data.get("rooms", []):
            if room.get("name") == self.room_name:
                return room
        return None


class BoilerMpcRoomTooHotBinarySensor(BoilerMpcRoomDemandBinarySensor):
    _attr_device_class = BinarySensorDeviceClass.HEAT

    def __init__(self, coordinator, entry, room_name: str):
        super().__init__(coordinator, entry, room_name)
        self._attr_name = f"Boiler MPC {room_name} Too Hot"
        self._attr_unique_id = f"{entry.entry_id}_{room_name}_too_hot"

    @property
    def is_on(self):
        room = self._room()
        return bool(room and (room.get("too_hot_now") or room.get("too_hot_soon")))

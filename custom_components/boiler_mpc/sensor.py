from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorDeviceClass, SensorStateClass
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    rooms = entry.options.get("rooms", [])

    entities = [
        BoilerMpcStatusSensor(coordinator, entry),
        BoilerMpcBoilerNumericSensor(coordinator, entry),
        BoilerMpcWantedNumericSensor(coordinator, entry),
        BoilerMpcOutdoorSensor(coordinator, entry),
    ]

    for room in rooms:
        name = room["name"]
        entities.extend([
            BoilerMpcRoomPredictionOnSensor(coordinator, entry, name),
            BoilerMpcRoomPredictionOffSensor(coordinator, entry, name),
            BoilerMpcRoomTargetSensor(coordinator, entry, name),
            BoilerMpcRoomCurrentMirrorSensor(coordinator, entry, name),
        ])

    async_add_entities(entities)


class BoilerMpcBaseSensor(CoordinatorEntity, SensorEntity):
    def _room(self, name):
        for room in self.coordinator.data.get("rooms", []):
            if room.get("name") == name:
                return room
        return None


class BoilerMpcStatusSensor(BoilerMpcBaseSensor):
    _attr_icon = "mdi:home-thermometer-outline"

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_name = "Boiler MPC Status"
        self._attr_unique_id = f"{entry.entry_id}_status"

    @property
    def native_value(self):
        boiler_on = self.coordinator.data.get("boiler_on")
        if boiler_on is None:
            return "unavailable"
        return "on" if boiler_on else "off"

    @property
    def extra_state_attributes(self):
        return self.coordinator.data


class BoilerMpcBoilerNumericSensor(BoilerMpcBaseSensor):
    _attr_icon = "mdi:power"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_name = "Boiler MPC Boiler Numeric"
        self._attr_unique_id = f"{entry.entry_id}_boiler_numeric"

    @property
    def native_value(self):
        return self.coordinator.data.get("boiler_on_numeric")


class BoilerMpcWantedNumericSensor(BoilerMpcBaseSensor):
    _attr_icon = "mdi:heat-wave"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_name = "Boiler MPC Wanted Numeric"
        self._attr_unique_id = f"{entry.entry_id}_wanted_numeric"

    @property
    def native_value(self):
        return self.coordinator.data.get("wanted_on_numeric")


class BoilerMpcOutdoorSensor(BoilerMpcBaseSensor):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "°C"

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_name = "Boiler MPC Outdoor Temperature"
        self._attr_unique_id = f"{entry.entry_id}_outdoor"

    @property
    def native_value(self):
        return self.coordinator.data.get("outdoor_c")


class BoilerMpcRoomPredictionOnSensor(BoilerMpcBaseSensor):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "°C"

    def __init__(self, coordinator, entry, room_name: str):
        super().__init__(coordinator)
        self.room_name = room_name
        self._attr_name = f"Boiler MPC {room_name} Prediction If ON"
        self._attr_unique_id = f"{entry.entry_id}_{room_name}_prediction_on"

    @property
    def native_value(self):
        room = self._room(self.room_name)
        return None if room is None else room.get("predicted_if_boiler_on_c")

    @property
    def extra_state_attributes(self):
        return self._room(self.room_name) or {}


class BoilerMpcRoomPredictionOffSensor(BoilerMpcBaseSensor):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "°C"

    def __init__(self, coordinator, entry, room_name: str):
        super().__init__(coordinator)
        self.room_name = room_name
        self._attr_name = f"Boiler MPC {room_name} Prediction If OFF"
        self._attr_unique_id = f"{entry.entry_id}_{room_name}_prediction_off"

    @property
    def native_value(self):
        room = self._room(self.room_name)
        return None if room is None else room.get("predicted_if_boiler_off_c")

    @property
    def extra_state_attributes(self):
        return self._room(self.room_name) or {}


class BoilerMpcRoomTargetSensor(BoilerMpcBaseSensor):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "°C"

    def __init__(self, coordinator, entry, room_name: str):
        super().__init__(coordinator)
        self.room_name = room_name
        self._attr_name = f"Boiler MPC {room_name} Target"
        self._attr_unique_id = f"{entry.entry_id}_{room_name}_target"

    @property
    def native_value(self):
        room = self._room(self.room_name)
        return None if room is None else room.get("target_c")


class BoilerMpcRoomCurrentMirrorSensor(BoilerMpcBaseSensor):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "°C"

    def __init__(self, coordinator, entry, room_name: str):
        super().__init__(coordinator)
        self.room_name = room_name
        self._attr_name = f"Boiler MPC {room_name} Current"
        self._attr_unique_id = f"{entry.entry_id}_{room_name}_current"

    @property
    def native_value(self):
        room = self._room(self.room_name)
        return None if room is None else room.get("current_c")

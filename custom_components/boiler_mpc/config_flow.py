from __future__ import annotations

import json
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.helpers import selector

from .const import DOMAIN


DEFAULT_ROOMS = [
    {
        "name": "living_room",
        "temperature_sensor": "sensor.living_room_temperature",
        "trv_entity": "climate.living_room_trv",
        "trv_valve_sensor": "",
        "trv_sync_enabled": True,
        "trv_min_setpoint_c": 4.0,
        "trv_max_setpoint_c": 35.0,
        "day_target_c": 21.0,
        "night_target_c": 17.0,
        "day_start": "",
        "night_start": "",
        "priority": 1.0
    },
    {
        "name": "victoria_room",
        "temperature_sensor": "sensor.victoria_room_temperature",
        "trv_entity": "",
        "trv_valve_sensor": "",
        "trv_sync_enabled": True,
        "trv_min_setpoint_c": 4.0,
        "trv_max_setpoint_c": 35.0,
        "day_target_c": 17.0,
        "night_target_c": 17.0,
        "day_start": "",
        "night_start": "",
        "priority": 1.0
    },
    {
        "name": "veronica_room",
        "temperature_sensor": "",
        "trv_entity": "climate.veronica_room_trv",
        "trv_valve_sensor": "",
        "trv_sync_enabled": True,
        "trv_min_setpoint_c": 4.0,
        "trv_max_setpoint_c": 35.0,
        "day_target_c": 17.0,
        "night_target_c": 17.0,
        "day_start": "",
        "night_start": "",
        "priority": 0.7
    }
]


def config_schema(defaults: dict | None = None):
    defaults = defaults or {}
    return vol.Schema(
        {
            vol.Required("boiler_switch", default=defaults.get("boiler_switch", "switch.boiler_relay")):
                selector.EntitySelector(selector.EntitySelectorConfig(domain=["switch", "climate"])),
            vol.Required("outdoor_sensor", default=defaults.get("outdoor_sensor", "sensor.outdoor_temperature")):
                selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor")),
            vol.Required("rooms_json", default=defaults.get("rooms_json", json.dumps(DEFAULT_ROOMS, indent=2))):
                selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
            vol.Required("day_start", default=defaults.get("day_start", "07:00")): str,
            vol.Required("night_start", default=defaults.get("night_start", "22:00")): str,
            vol.Required("sample_seconds", default=defaults.get("sample_seconds", 300)): int,
            vol.Required("sensor_stale_seconds", default=defaults.get("sensor_stale_seconds", 10800)): int,
            vol.Required("startup_grace_seconds", default=defaults.get("startup_grace_seconds", 60)): int,
            vol.Required("prediction_minutes", default=defaults.get("prediction_minutes", 30)): int,
            vol.Required("min_on_seconds", default=defaults.get("min_on_seconds", 600)): int,
            vol.Required("min_off_seconds", default=defaults.get("min_off_seconds", 600)): int,
            vol.Required("max_on_seconds", default=defaults.get("max_on_seconds", 3600)): int,
            vol.Required("safety_margin_c", default=defaults.get("safety_margin_c", 0.7)): float,
            vol.Required("weather_compensation", default=defaults.get("weather_compensation", True)): bool,
            vol.Required("sync_trv_setpoints", default=defaults.get("sync_trv_setpoints", True)): bool,
            vol.Required("boiler_heat_setpoint_c", default=float(defaults.get("boiler_heat_setpoint_c", 30.0))):
                selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=5.0,
                        max=35.0,
                        step=0.5,
                        mode=selector.NumberSelectorMode.BOX,
                        unit_of_measurement="°C",
                    )
                ),
            vol.Required("boiler_off_setpoint_c", default=float(defaults.get("boiler_off_setpoint_c", 5.0))):
                selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=5.0,
                        max=20.0,
                        step=0.5,
                        mode=selector.NumberSelectorMode.BOX,
                        unit_of_measurement="°C",
                    )
                ),
        }
    )


class BoilerMpcConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}

        if user_input is not None:
            try:
                rooms = json.loads(user_input["rooms_json"])
                validate_rooms(rooms)
                user_input["rooms"] = rooms
            except Exception:
                errors["rooms_json"] = "invalid_rooms_json"
            else:
                await self.async_set_unique_id("boiler_mpc")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title="Boiler MPC", data={}, options=user_input)

        return self.async_show_form(step_id="user", data_schema=config_schema(), errors=errors)

    @staticmethod
    def async_get_options_flow(config_entry):
        return BoilerMpcOptionsFlow(config_entry)


class BoilerMpcOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, config_entry):
        self._entry = config_entry

    async def async_step_init(self, user_input=None):
        errors = {}

        defaults = dict(self._entry.options)
        if "rooms" in defaults:
            defaults["rooms_json"] = json.dumps(defaults["rooms"], indent=2)

        if user_input is not None:
            try:
                rooms = json.loads(user_input["rooms_json"])
                validate_rooms(rooms)
                user_input["rooms"] = rooms
            except Exception:
                errors["rooms_json"] = "invalid_rooms_json"
            else:
                return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(step_id="init", data_schema=config_schema(defaults), errors=errors)


def validate_rooms(rooms):
    if not isinstance(rooms, list) or not rooms:
        raise ValueError("rooms must be a non-empty list")

    required = [
        "name",
        "day_target_c",
        "night_target_c",
        "priority",
    ]

    for room in rooms:
        if not isinstance(room, dict):
            raise ValueError("each room must be an object")
        for key in required:
            if key not in room:
                raise ValueError(f"room missing {key}")
        room.setdefault("temperature_sensor", "")
        room.setdefault("trv_entity", "")
        room.setdefault("trv_valve_sensor", "")

        # TRV sync is inferred from trv_entity. Empty/missing TRV entity means
        # the MPC will not control that room's TRV, even if an old config still
        # contains trv_sync_enabled=true.
        if not str(room.get("trv_entity") or "").strip():
            room["trv_sync_enabled"] = False
        else:
            room.setdefault("trv_sync_enabled", True)

        room.setdefault("trv_min_setpoint_c", None)
        room.setdefault("trv_max_setpoint_c", None)
        validate_trv_setpoint_limits(room)
        room.setdefault("day_start", "")
        room.setdefault("night_start", "")


def validate_trv_setpoint_limits(room: dict) -> None:
    min_sp = room.get("trv_min_setpoint_c")
    max_sp = room.get("trv_max_setpoint_c")

    if min_sp in ("", None) and max_sp in ("", None):
        return

    if min_sp in ("", None) or max_sp in ("", None):
        raise ValueError("trv_min_setpoint_c and trv_max_setpoint_c must be configured together")

    try:
        min_sp = float(min_sp)
        max_sp = float(max_sp)
    except (TypeError, ValueError) as exc:
        raise ValueError("TRV setpoint limits must be numbers") from exc

    if min_sp < 4.0 or max_sp > 35.0:
        raise ValueError("TRV setpoint limits must be within 4.0 - 35.0 °C")

    if min_sp > max_sp:
        raise ValueError("trv_min_setpoint_c cannot be greater than trv_max_setpoint_c")

    room["trv_min_setpoint_c"] = min_sp
    room["trv_max_setpoint_c"] = max_sp

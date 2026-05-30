# Boiler MPC — Home Assistant Native Production Package

This package is a native Home Assistant custom integration. It is not Docker and not an add-on.

## Install

Copy this folder:

```text
custom_components/boiler_mpc
```

to:

```text
/config/custom_components/boiler_mpc
```

Final structure:

```text
/config/custom_components/boiler_mpc/
  __init__.py
  manifest.json
  config_flow.py
  const.py
  mpc.py
  sensor.py
  binary_sensor.py
  switch.py
  services.yaml
  strings.json
  translations/en.json
```

Restart Home Assistant.

Then add it:

```text
Settings → Devices & services → Add integration → Boiler MPC
```

## What it creates

Core status:

```text
sensor.boiler_mpc_status
switch.boiler_mpc_controller_enabled
binary_sensor.boiler_mpc_heat_demand
sensor.boiler_mpc_boiler_numeric
sensor.boiler_mpc_wanted_numeric
sensor.boiler_mpc_outdoor_temperature
```

Per room:

```text
sensor.boiler_mpc_living_current
sensor.boiler_mpc_living_target
sensor.boiler_mpc_living_prediction_if_on
sensor.boiler_mpc_living_prediction_if_off
binary_sensor.boiler_mpc_living_demand
binary_sensor.boiler_mpc_living_too_hot
```

Entity names depend on your room names.

## Dashboard

Dashboard examples are in:

```text
dashboard/
```

Recommended:

1. Install **ApexCharts Card** from HACS.
2. Add `dashboard/apexcharts-large-graph.yaml` as a manual card.
3. Add `dashboard/status-markdown.yaml` below it.
4. Add `dashboard/entities-diagnostics.yaml` for debugging.

## Services

```text
boiler_mpc.force_update
boiler_mpc.enable
boiler_mpc.disable
```

## Recorder / Database

No separate SQLite database is needed. Home Assistant Recorder stores the generated sensors and binary sensors automatically.

This means your large graph can use normal HA history.

## Room JSON example

```json
[
  {
    "name": "living",
    "temperature_sensor": "sensor.living_room_temperature",
    "trv_entity": "climate.living_room_trv",
    "trv_valve_sensor": "",
    "day_target_c": 21.0,
    "night_target_c": 17.0,
    "heat_rate_c_per_hour": 1.1,
    "cool_rate_c_per_hour_at_0c": 0.35,
    "priority": 1.0
  },
  {
    "name": "bedroom_1",
    "temperature_sensor": "sensor.bedroom_1_temperature",
    "trv_entity": "climate.bedroom_1_trv",
    "trv_valve_sensor": "",
    "day_target_c": 17.0,
    "night_target_c": 17.0,
    "heat_rate_c_per_hour": 0.8,
    "cool_rate_c_per_hour_at_0c": 0.28,
    "priority": 1.0
  }
]
```

## Safety

Keep existing boiler safety controls. This integration only supervises an ON/OFF relay.
Do not bypass boiler manufacturer safety devices, frost protection, pump overrun, pressure protection, gas safety controls, or existing high-limit thermostats.


## Hive SLR1c / Zigbee2MQTT

Version 1.1.0 supports `climate.xxx` boiler control entities such as Hive SLR1c through Zigbee2MQTT or HA-Hive-Local-Thermostat.

Use your Hive climate entity as the boiler control entity.



## v1.2.0 Zigbee2MQTT / Hive / mixed room support

Rooms now support:
- temperature sensor only
- TRV/valve only
- both temperature sensor and TRV/valve

For Zigbee2MQTT TRVs, Boiler MPC tries to read current/local temperature, target temperature, valve position/heating demand, and hvac/running state.

Valve-only rooms can call for heat, but they do not provide prediction or overheat protection.


## v1.3.0 TRV protection and Hive actuator mode

- `sync_trv_setpoints`: automatically sets room TRV setpoints to day/night targets.
- Bedrooms can be protected at night by setting `night_target_c` to 17.
- Hive climate entity is treated as boiler actuator only.
- Room temperatures should come from Sonoff wall sensors, not the Hive thermostat.
- Climate boiler control sets high setpoint when ON and low setpoint when OFF.


## v1.3.1

Fixes config flow validation for climate boiler ON/OFF setpoints by using Home Assistant number selectors.


## v1.4.0 Per-room schedules

Rooms can optionally include:

```json
"day_start": "07:00",
"night_start": "22:30"
```

If omitted or empty, the global schedule is used.

TRV setpoint sync now uses each room's own active target.

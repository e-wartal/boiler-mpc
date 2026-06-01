from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta, timezone
import logging
import math
import time

from homeassistant.helpers.storage import Store

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

VALVE_ATTR_KEYS = ("valve_position", "position", "pi_heating_demand", "heating_demand", "occupied_heating_demand", "percentage")
TEMP_ATTR_KEYS = ("current_temperature", "local_temperature", "temperature")

_LOGGER = logging.getLogger(__name__)

LEARNED_RATES_STORAGE_VERSION = 1
LEARNED_RATES_STORAGE_KEY = "boiler_mpc_learned_rates"

DEFAULT_HEAT_RATE_C_PER_HOUR = 0.8
DEFAULT_COOL_RATE_C_PER_HOUR_AT_0C = 0.3
MIN_LEARN_INTERVAL_SECONDS = 5 * 60
MAX_LEARN_INTERVAL_SECONDS = 90 * 60
MIN_TEMP_CHANGE_C = 0.03
RATE_EMA_ALPHA = 0.18

LOW_CONFIDENCE_SAMPLES = 10
HIGH_CONFIDENCE_SAMPLES = 50
DEFAULT_SENSOR_STALE_SECONDS = 10800
DEFAULT_STARTUP_GRACE_SECONDS = 60
RATE_SAVE_MIN_INTERVAL_SECONDS = 5 * 60


@dataclass
class RoomStatus:
    name: str
    available: bool
    source: str | None = None
    mode: str | None = None
    day_start: str | None = None
    night_start: str | None = None
    current_c: float | None = None
    target_c: float | None = None
    predicted_if_boiler_on_c: float | None = None
    predicted_if_boiler_off_c: float | None = None
    prediction_delta_c: float | None = None
    trv_target_c: float | None = None
    trv_valve_percent: float | None = None
    trv_open_enough: bool = True
    heat_demand: bool = False
    valve_only_demand: bool = False
    too_hot_now: bool = False
    too_hot_soon: bool = False
    reason: str | None = None
    learned_heat_rate_c_per_hour: float | None = None
    learned_cool_rate_c_per_hour_at_0c: float | None = None
    heat_samples: int = 0
    cool_samples: int = 0
    heat_learning_confidence: str = "low"
    cool_learning_confidence: str = "low"
    heat_rate_stddev_c_per_hour: float | None = None
    cool_rate_stddev_c_per_hour_at_0c: float | None = None
    last_heat_update: str | None = None
    last_cool_update: str | None = None
    sensor_age: str | None = None
    sensor_age_s: int | None = None
    sensor_stale: bool = False
    sensor_status: str = "unknown"
    last_temperature_update: str | None = None

    def as_dict(self):
        return self.__dict__


def parse_hhmm(value: str) -> dtime:
    hour, minute = value.split(":")
    return dtime(int(hour), int(minute))


def is_daytime(now: datetime, day_start: str, night_start: str) -> bool:
    t = now.time()
    ds = parse_hhmm(day_start)
    ns = parse_hhmm(night_start)
    if ds < ns:
        return ds <= t < ns
    return t >= ds or t < ns


def as_float_state(state) -> float | None:
    if state is None:
        return None
    try:
        if state.state in (None, "unknown", "unavailable"):
            return None
        return float(state.state)
    except (TypeError, ValueError):
        return None


def as_float_value(value) -> float | None:
    try:
        if value in (None, "unknown", "unavailable", ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def attr_float(state, keys: tuple[str, ...]) -> float | None:
    if state is None:
        return None
    for key in keys:
        value = as_float_value(state.attributes.get(key))
        if value is not None:
            return value
    return None


def climate_target(state) -> float | None:
    if state is None:
        return None
    for key in ("temperature", "target_temp_high", "target_temp_low", "occupied_heating_setpoint"):
        value = as_float_value(state.attributes.get(key))
        if value is not None:
            return value
    return None


def hvac_action_demands_heat(state) -> bool:
    if state is None:
        return False
    return (
        state.attributes.get("hvac_action") == "heating"
        or state.attributes.get("running_state") in ("heat", "heating", "heat_state_on")
        or state.state in ("heat", "auto")
    )


def weather_factor(outdoor_c: float | None) -> float:
    if outdoor_c is None:
        return 1.0
    if outdoor_c <= 0:
        return 1.15
    if outdoor_c <= 8:
        return 1.0
    if outdoor_c <= 12:
        return 0.75
    if outdoor_c <= 15:
        return 0.55
    return 0.35


def outdoor_delta_factor(current_c: float, outdoor_c: float | None) -> float:
    outside = outdoor_c if outdoor_c is not None else 8.0
    return max(0.15, (current_c - outside) / max(1.0, current_c))


def predicted_temperature(
    current_c: float,
    outdoor_c: float | None,
    rates: dict,
    boiler_on: bool,
    horizon_hours: float,
    weather_compensation: bool,
) -> float:
    cool_rate = float(rates.get("cool_rate_c_per_hour_at_0c", DEFAULT_COOL_RATE_C_PER_HOUR_AT_0C))
    heat_rate = float(rates.get("heat_rate_c_per_hour", DEFAULT_HEAT_RATE_C_PER_HOUR))
    cooling = cool_rate * outdoor_delta_factor(current_c, outdoor_c) * horizon_hours
    heating = heat_rate * (weather_factor(outdoor_c) if weather_compensation else 1.0) * horizon_hours if boiler_on else 0.0
    return current_c + heating - cooling


def clamp(value: float, min_value: float, max_value: float) -> float:
    return max(min_value, min(max_value, value))


def format_hhmmss(seconds: float | int | None) -> str:
    if seconds is None:
        seconds = 0
    total_seconds = max(0, int(seconds))
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    secs = total_seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_dashboard_datetime(dt_obj: datetime | None) -> str:
    if dt_obj is None:
        return "Unknown"

    local_dt = dt_obj.astimezone() if dt_obj.tzinfo else dt_obj

    return (
        f"{local_dt.day} "
        f"{local_dt.strftime('%B %Y')} "
        f"at "
        f"{local_dt.strftime('%H:%M:%S')}"
    )


def ts_to_local_iso(ts: float | None) -> str:
    if ts is None:
        return "Unknown"
    return format_dashboard_datetime(datetime.fromtimestamp(ts))


def state_age_seconds(state, now_utc: datetime) -> int | None:
    if state is None or state.last_updated is None:
        return None
    try:
        last_updated = state.last_updated
        if last_updated.tzinfo is None:
            last_updated = last_updated.replace(tzinfo=timezone.utc)
        return max(0, int((now_utc - last_updated).total_seconds()))
    except Exception:
        return None


def state_last_updated_iso(state) -> str | None:
    if state is None or state.last_updated is None:
        return None
    return state.last_updated.isoformat(timespec="seconds")


def state_is_available(state) -> bool:
    return state is not None and state.state not in (None, "unknown", "unavailable")


def state_value(state) -> str | None:
    if state is None:
        return None
    return state.state


def entity_exists(hass: HomeAssistant, entity_id: str) -> bool:
    return hass.states.get(entity_id) is not None


def display_text(value) -> str:
    """Return a consistent human-readable display value for dashboards.

    Dashboard-facing strings use one style: first word starts with a capital
    letter, following words are lower-case where possible. Internal values are
    kept unchanged for automations and backwards compatibility.
    """
    if value is None:
        return "None"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(item) for item in value) if value else "None"

    text = str(value).strip()
    if not text:
        return "None"

    text = text.replace("_", " ")

    if ":" in text:
        prefix, rest = text.split(":", 1)
        prefix = prefix.strip().lower().capitalize()
        rest = rest.strip()
        if rest:
            rest = rest[0].lower() + rest[1:]
            return f"{prefix}: {rest}"
        return prefix

    return text.lower().capitalize()


def add_display_fields(data: dict) -> dict:
    """Add dashboard display fields without changing automation-safe values."""
    data["boiler_on_display"] = display_text("Unavailable" if data.get("boiler_on") is None else ("On" if data.get("boiler_on") else "Off"))
    data["wanted_on_display"] = display_text(data.get("wanted_on"))
    data["applied_wanted_on_display"] = display_text(data.get("applied_wanted_on"))
    data["controller_health_display"] = display_text(data.get("controller_health"))
    data["reason_display"] = display_text(data.get("reason"))
    data["mode_display"] = display_text(data.get("mode"))
    data["anti_cycle_state_display"] = display_text(data.get("anti_cycle_state"))
    data["block_reason_display"] = display_text(data.get("block_reason"))
    data["startup_safety_action_display"] = display_text(data.get("startup_safety_action"))
    data["active_demands_display"] = display_text(data.get("active_demands"))
    data["stale_room_list_display"] = display_text(data.get("stale_room_list"))
    data["healthy_rooms_display"] = display_text(data.get("healthy_rooms"))
    data["stale_rooms_display"] = display_text(data.get("stale_rooms"))
    data["boiler_entity_state_display"] = display_text(data.get("boiler_entity_state"))
    data["boiler_entity_available_display"] = display_text(data.get("boiler_entity_available"))
    data["last_update_display"] = data.get("last_update") or "Unknown"
    return data


@dataclass
class LearnedRoomModel:
    heat_rate_c_per_hour: float = DEFAULT_HEAT_RATE_C_PER_HOUR
    cool_rate_c_per_hour_at_0c: float = DEFAULT_COOL_RATE_C_PER_HOUR_AT_0C
    heat_samples: int = 0
    cool_samples: int = 0
    heat_learning_confidence: str = "low"
    cool_learning_confidence: str = "low"
    heat_rate_stddev_c_per_hour: float | None = None
    cool_rate_stddev_c_per_hour_at_0c: float | None = None
    last_heat_update: str | None = None
    last_cool_update: str | None = None
    heat_rate_mean_c_per_hour: float | None = None
    heat_rate_m2: float = 0.0
    cool_rate_mean_c_per_hour_at_0c: float | None = None
    cool_rate_m2: float = 0.0
    last_heat_update_ts: float | None = None
    last_cool_update_ts: float | None = None
    last_temp_c: float | None = None
    last_outdoor_c: float | None = None
    last_boiler_on: bool | None = None
    last_ts: float | None = None
    dirty: bool = False

    def rates(self) -> dict:
        return {
            "heat_rate_c_per_hour": self.heat_rate_c_per_hour,
            "cool_rate_c_per_hour_at_0c": self.cool_rate_c_per_hour_at_0c,
        }

    def to_storage(self) -> dict:
        return {
            "heat_rate_c_per_hour": round(self.heat_rate_c_per_hour, 4),
            "cool_rate_c_per_hour_at_0c": round(self.cool_rate_c_per_hour_at_0c, 4),
            "heat_samples": self.heat_samples,
            "cool_samples": self.cool_samples,
            "heat_rate_mean_c_per_hour": self._round_or_none(self.heat_rate_mean_c_per_hour, 4),
            "heat_rate_m2": round(self.heat_rate_m2, 6),
            "cool_rate_mean_c_per_hour_at_0c": self._round_or_none(self.cool_rate_mean_c_per_hour_at_0c, 4),
            "cool_rate_m2": round(self.cool_rate_m2, 6),
            "last_heat_update_ts": self.last_heat_update_ts,
            "last_cool_update_ts": self.last_cool_update_ts,
        }

    @classmethod
    def from_storage(cls, data: dict | None):
        data = data or {}
        return cls(
            heat_rate_c_per_hour=clamp(as_float_value(data.get("heat_rate_c_per_hour")) or DEFAULT_HEAT_RATE_C_PER_HOUR, 0.1, 4.0),
            cool_rate_c_per_hour_at_0c=clamp(as_float_value(data.get("cool_rate_c_per_hour_at_0c")) or DEFAULT_COOL_RATE_C_PER_HOUR_AT_0C, 0.03, 1.5),
            heat_samples=max(0, int(data.get("heat_samples", 0))),
            cool_samples=max(0, int(data.get("cool_samples", 0))),
            heat_rate_mean_c_per_hour=as_float_value(data.get("heat_rate_mean_c_per_hour")),
            heat_rate_m2=max(0.0, as_float_value(data.get("heat_rate_m2")) or 0.0),
            cool_rate_mean_c_per_hour_at_0c=as_float_value(data.get("cool_rate_mean_c_per_hour_at_0c")),
            cool_rate_m2=max(0.0, as_float_value(data.get("cool_rate_m2")) or 0.0),
            last_heat_update_ts=as_float_value(data.get("last_heat_update_ts")),
            last_cool_update_ts=as_float_value(data.get("last_cool_update_ts")),
        )

    def observe(self, temp_c: float, outdoor_c: float | None, boiler_on: bool, now_ts: float, weather_compensation: bool) -> None:
        if self.last_temp_c is None or self.last_ts is None or self.last_boiler_on is None:
            self._remember(temp_c, outdoor_c, boiler_on, now_ts)
            return

        dt_seconds = now_ts - self.last_ts
        if dt_seconds < MIN_LEARN_INTERVAL_SECONDS:
            # Keep the older sample so short Home Assistant update intervals
            # can accumulate enough time for a reliable rate estimate.
            return

        if dt_seconds > MAX_LEARN_INTERVAL_SECONDS or self.last_boiler_on != boiler_on:
            self._remember(temp_c, outdoor_c, boiler_on, now_ts)
            return

        dt_hours = dt_seconds / 3600.0
        delta_c = temp_c - self.last_temp_c
        avg_temp_c = (temp_c + self.last_temp_c) / 2.0
        avg_outdoor_c = outdoor_c if outdoor_c is not None else self.last_outdoor_c
        cool_per_hour = self.cool_rate_c_per_hour_at_0c * outdoor_delta_factor(avg_temp_c, avg_outdoor_c)

        if boiler_on and delta_c > MIN_TEMP_CHANGE_C:
            heat_per_hour = (delta_c / dt_hours) + cool_per_hour
            if weather_compensation:
                heat_per_hour = heat_per_hour / weather_factor(avg_outdoor_c)
            learned_heat = clamp(heat_per_hour, 0.1, 4.0)
            self.heat_rate_c_per_hour = self._ema(
                self.heat_rate_c_per_hour,
                learned_heat,
                self.heat_samples,
            )
            self.heat_samples += 1
            self.last_heat_update_ts = now_ts
            self._update_heat_stats(learned_heat)
            self.dirty = True

        elif not boiler_on and delta_c < -MIN_TEMP_CHANGE_C:
            delta_factor = outdoor_delta_factor(avg_temp_c, avg_outdoor_c)
            learned_cool = clamp((-delta_c / dt_hours) / delta_factor, 0.03, 1.5)
            self.cool_rate_c_per_hour_at_0c = self._ema(
                self.cool_rate_c_per_hour_at_0c,
                learned_cool,
                self.cool_samples,
            )
            self.cool_samples += 1
            self.last_cool_update_ts = now_ts
            self._update_cool_stats(learned_cool)
            self.dirty = True

        self._remember(temp_c, outdoor_c, boiler_on, now_ts)

    def heat_confidence(self) -> str:
        return self._confidence(self.heat_samples)

    def cool_confidence(self) -> str:
        return self._confidence(self.cool_samples)

    def heat_stddev(self) -> float | None:
        return self._stddev(self.heat_rate_m2, self.heat_samples)

    def cool_stddev(self) -> float | None:
        return self._stddev(self.cool_rate_m2, self.cool_samples)

    def last_heat_update_iso(self) -> str | None:
        return self._ts_to_iso(self.last_heat_update_ts)

    def last_cool_update_iso(self) -> str | None:
        return self._ts_to_iso(self.last_cool_update_ts)

    def _update_heat_stats(self, value: float) -> None:
        self.heat_rate_mean_c_per_hour, self.heat_rate_m2 = self._update_stats(
            self.heat_rate_mean_c_per_hour,
            self.heat_rate_m2,
            self.heat_samples,
            value,
        )

    def _update_cool_stats(self, value: float) -> None:
        self.cool_rate_mean_c_per_hour_at_0c, self.cool_rate_m2 = self._update_stats(
            self.cool_rate_mean_c_per_hour_at_0c,
            self.cool_rate_m2,
            self.cool_samples,
            value,
        )

    @staticmethod
    def _confidence(sample_count: int) -> str:
        if sample_count < LOW_CONFIDENCE_SAMPLES:
            return "low"
        if sample_count < HIGH_CONFIDENCE_SAMPLES:
            return "medium"
        return "high"

    @staticmethod
    def _stddev(m2: float, sample_count: int) -> float | None:
        if sample_count < 2:
            return None
        return math.sqrt(max(0.0, m2 / (sample_count - 1)))

    @staticmethod
    def _update_stats(mean: float | None, m2: float, sample_count: int, value: float) -> tuple[float, float]:
        # sample_count is the number of samples before adding this value.
        # Keep Welford statistics consistent so stddev survives restarts and
        # confidence is based on real persisted sample counts.
        if sample_count <= 0 or mean is None:
            return value, 0.0
        new_count = sample_count + 1
        delta = value - mean
        new_mean = mean + delta / new_count
        delta2 = value - new_mean
        return new_mean, m2 + delta * delta2

    @staticmethod
    def _ts_to_iso(ts: float | None) -> str | None:
        if ts is None:
            return None
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _round_or_none(value: float | None, ndigits: int) -> float | None:
        return None if value is None else round(value, ndigits)

    def _remember(self, temp_c: float, outdoor_c: float | None, boiler_on: bool, now_ts: float) -> None:
        self.last_temp_c = temp_c
        self.last_outdoor_c = outdoor_c
        self.last_boiler_on = boiler_on
        self.last_ts = now_ts

    @staticmethod
    def _ema(previous: float, new_value: float, sample_count: int) -> float:
        # First few samples adapt faster; afterwards use a stable EMA.
        alpha = 1.0 / float(sample_count + 1) if sample_count < 4 else RATE_EMA_ALPHA
        return previous + alpha * (new_value - previous)


class BoilerMpcController:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        self.hass = hass
        self.entry = entry
        self.last_change_ts = 0.0
        self.last_command: bool | None = None
        self.enabled = True
        self.latest: dict = {"boiler_on": None, "wanted_on": False, "reason": "starting", "rooms": [], "active_demands": [], "enabled": True, "anti_cycle": {}, "boiler_entity_available": False}
        self._rate_store = Store(hass, LEARNED_RATES_STORAGE_VERSION, f"{LEARNED_RATES_STORAGE_KEY}_{entry.entry_id}")
        self._rate_models: dict[str, LearnedRoomModel] = {}
        self._rates_loaded = False
        self._last_rate_save_ts = 0.0
        self._startup_safety_checked = False
        self._startup_safety_action: str | None = None
        self._startup_ts = time.time()

    async def async_update(self) -> dict:
        await self._async_load_rate_models()

        cfg = self.entry.options
        now = datetime.now()
        daytime = is_daytime(now, cfg["day_start"], cfg["night_start"])
        horizon_hours = int(cfg["prediction_minutes"]) / 60.0
        boiler_control = cfg["boiler_switch"]

        boiler_state = self.hass.states.get(boiler_control)
        boiler_entity_exists = boiler_state is not None
        boiler_entity_available = state_is_available(boiler_state)
        boiler_entity_state = state_value(boiler_state)
        boiler_is_on = self._boiler_entity_is_on(boiler_control, boiler_state)
        outdoor_c = as_float_state(self.hass.states.get(cfg["outdoor_sensor"]))

        startup_grace_seconds = int(cfg.get("startup_grace_seconds", DEFAULT_STARTUP_GRACE_SECONDS))
        startup_elapsed = time.time() - self._startup_ts
        if startup_grace_seconds > 0 and startup_elapsed < startup_grace_seconds:
            remaining_s = max(0, startup_grace_seconds - int(startup_elapsed))
            anti_cycle = {
                "state": "startup_grace",
                "block_reason": "waiting_for_entities",
                "last_boiler_change": ts_to_local_iso(self.last_change_ts) if self.last_change_ts else None,
                "boiler_state_duration_s": 0,
                "boiler_state_duration": "00:00:00",
                "min_on_remaining_s": 0,
                "min_on_remaining": "00:00:00",
                "min_off_remaining_s": 0,
                "min_off_remaining": "00:00:00",
                "max_on_remaining_s": 0,
                "max_on_remaining": "00:00:00",
                "next_allowed_change_at": None,
                "next_allowed_change_in_s": remaining_s,
                "next_allowed_change_in": format_hhmmss(remaining_s),
                "boiler_entity_state": boiler_entity_state or "missing",
                "startup_safety_action": "waiting_startup_grace",
            }

            actual_now = boiler_is_on if boiler_entity_available else None
            self.latest = {
                "last_update": format_dashboard_datetime(now),
                "mode": "day" if daytime else "night",
                "outdoor_c": outdoor_c,
                "boiler_on": actual_now,
                "boiler_on_numeric": None if actual_now is None else (1 if actual_now else 0),
                "boiler_entity_id": boiler_control,
                "boiler_entity_exists": boiler_entity_exists,
                "boiler_entity_available": boiler_entity_available,
                "boiler_entity_state": boiler_entity_state or "missing",
                "wanted_on": False,
                "wanted_on_numeric": 0,
                "applied_wanted_on": False,
                "reason": "STARTING: waiting for entities",
                "anti_cycle": anti_cycle,
                "startup_safety_action": "waiting_startup_grace",
                "startup_grace_remaining_s": remaining_s,
                "startup_grace_remaining": format_hhmmss(remaining_s),
                "anti_cycle_state": anti_cycle.get("state"),
                "anti_cycle_block_reason": anti_cycle.get("block_reason"),
                "block_reason": anti_cycle.get("block_reason") or "none",
                "last_boiler_change": anti_cycle.get("last_boiler_change"),
                "min_on_remaining": anti_cycle.get("min_on_remaining"),
                "min_off_remaining": anti_cycle.get("min_off_remaining"),
                "max_on_remaining": anti_cycle.get("max_on_remaining"),
                "boiler_state_duration": anti_cycle.get("boiler_state_duration"),
                "next_allowed_change_at": anti_cycle.get("next_allowed_change_at"),
                "next_allowed_change_in": anti_cycle.get("next_allowed_change_in"),
                "healthy_rooms": 0,
                "stale_rooms": 0,
                "stale_room_list": [],
                "controller_health": "starting",
                "active_demands": [],
                "rooms": self.latest.get("rooms", []),
                "enabled": self.enabled,
            }
            add_display_fields(self.latest)
            return self.latest

        if cfg.get("sync_trv_setpoints", True):
            await self._sync_room_trv_setpoints(cfg, now)

        statuses: list[RoomStatus] = []
        demands: list[tuple[float, str]] = []
        safety_overheat = False

        for room in cfg["rooms"]:
            status = self._evaluate_room(room, now, outdoor_c, horizon_hours, cfg)
            statuses.append(status)

            if status.too_hot_now:
                safety_overheat = True

            if status.heat_demand:
                score = float(room.get("priority", 1.0))
                if status.current_c is not None and status.target_c is not None:
                    score *= max(0.1, status.target_c - status.current_c)
                elif status.valve_only_demand:
                    score *= 0.5
                demands.append((score, status.name))

        wanted_on = bool(demands) and not safety_overheat

        if not self.enabled:
            reason = "DISABLED: predictions only"
            wanted_to_apply = False
        elif safety_overheat:
            reason = "OFF: overheat safety"
            wanted_to_apply = False
        elif demands:
            demands.sort(reverse=True)
            reason = f"ON: demand from {demands[0][1]}"
            wanted_to_apply = True
        else:
            reason = "OFF: no room demand"
            wanted_to_apply = False

        startup_safety_action = None
        if not self._startup_safety_checked:
            if wanted_to_apply:
                # A verified heat demand exists, so normal MPC control will drive
                # the boiler state. Mark the startup safety check complete.
                self._startup_safety_checked = True
                startup_safety_action = "not_needed_heat_demand"
            elif state_is_available(boiler_state):
                # Safety-first startup sync: after Home Assistant restart/reload,
                # the physical relay/receiver can remain ON while the new MPC
                # instance has no memory of the previous command. When there is
                # no verified heat demand, send an explicit OFF command.
                if await self._set_boiler_entity(boiler_control, False, cfg, blocking=True):
                    self._startup_safety_checked = True
                    boiler_is_on = False
                    self.last_command = False
                    self.last_change_ts = time.time() - int(cfg["min_off_seconds"])
                    startup_safety_action = "forced_off_no_demand"
                    reason = "OFF: startup safety sync, no room demand"
                else:
                    # Keep retrying on later coordinator updates.
                    startup_safety_action = "pending_boiler_unavailable"
                    reason = "OFF: startup safety pending, boiler entity unavailable"
            else:
                # Do not mark startup safety complete. Hive/Zigbee climate
                # entities can appear after the integration starts, so retry
                # every update until the boiler entity is available.
                startup_safety_action = "pending_boiler_unavailable"
                reason = "OFF: startup safety pending, boiler entity unavailable"

        actual_after, final_reason, anti_cycle = await self._apply_boiler_state(boiler_control, wanted_to_apply, boiler_is_on, reason, cfg)
        if startup_safety_action:
            anti_cycle["startup_safety_action"] = startup_safety_action
            final_reason = reason
        if startup_safety_action:
            self._startup_safety_action = startup_safety_action

        # Re-read the boiler entity after any command. This avoids showing a
        # fake OFF state when the selected boiler control entity is actually
        # missing, unknown, or unavailable during Home Assistant startup.
        boiler_state_after = self.hass.states.get(boiler_control)
        boiler_entity_exists = boiler_state_after is not None
        boiler_entity_available = state_is_available(boiler_state_after)
        boiler_entity_state = state_value(boiler_state_after)
        if boiler_entity_available:
            actual_after = self._boiler_entity_is_on(boiler_control, boiler_state_after)
        else:
            actual_after = None
            anti_cycle["state"] = "boiler_unavailable"
            anti_cycle["block_reason"] = "boiler_entity_unavailable"
            anti_cycle["boiler_entity_state"] = boiler_entity_state or "missing"
        active_demands = [r.name for r in statuses if r.heat_demand]
        stale_room_list = [r.name for r in statuses if r.sensor_stale]
        healthy_rooms = len([r for r in statuses if r.available and not r.sensor_stale])
        stale_rooms = len(stale_room_list)
        controller_health = self._controller_health(statuses, stale_rooms)
        await self._async_save_rate_models_if_needed()

        self.latest = {
            "last_update": format_dashboard_datetime(now),
            "mode": "day" if daytime else "night",
            "outdoor_c": outdoor_c,
            "boiler_on": actual_after,
            "boiler_on_numeric": None if actual_after is None else (1 if actual_after else 0),
            "boiler_entity_id": boiler_control,
            "boiler_entity_exists": boiler_entity_exists,
            "boiler_entity_available": boiler_entity_available,
            "boiler_entity_state": boiler_entity_state or "missing",
            "wanted_on": wanted_on,
            "wanted_on_numeric": 1 if wanted_on else 0,
            "applied_wanted_on": wanted_to_apply,
            "reason": final_reason,
            "anti_cycle": anti_cycle,
            "startup_safety_action": self._startup_safety_action or anti_cycle.get("startup_safety_action") or "none",
            "startup_grace_remaining_s": 0,
            "startup_grace_remaining": "00:00:00",
            "anti_cycle_state": anti_cycle.get("state"),
            "anti_cycle_block_reason": anti_cycle.get("block_reason"),
            "block_reason": anti_cycle.get("block_reason") or "none",
            "last_boiler_change": anti_cycle.get("last_boiler_change"),
            "min_on_remaining": anti_cycle.get("min_on_remaining"),
            "min_off_remaining": anti_cycle.get("min_off_remaining"),
            "max_on_remaining": anti_cycle.get("max_on_remaining"),
            "boiler_state_duration": anti_cycle.get("boiler_state_duration"),
            "next_allowed_change_at": anti_cycle.get("next_allowed_change_at"),
            "next_allowed_change_in": anti_cycle.get("next_allowed_change_in"),
            "healthy_rooms": healthy_rooms,
            "stale_rooms": stale_rooms,
            "stale_room_list": stale_room_list,
            "controller_health": controller_health,
            "active_demands": active_demands,
            "rooms": [r.as_dict() for r in statuses],
            "enabled": self.enabled,
        }
        add_display_fields(self.latest)
        return self.latest

    def _evaluate_room(self, room: dict, now: datetime, outdoor_c: float | None, horizon_hours: float, cfg: dict) -> RoomStatus:
        name = room["name"]

        room_day_start = room.get("day_start") or cfg["day_start"]
        room_night_start = room.get("night_start") or cfg["night_start"]
        room_daytime = is_daytime(now, room_day_start, room_night_start)

        target = float(room["day_target_c"] if room_daytime else room["night_target_c"])
        temp_sensor = room.get("temperature_sensor") or None
        trv_entity = room.get("trv_entity") or None
        trv_valve_sensor = room.get("trv_valve_sensor") or None

        temp_state = self.hass.states.get(temp_sensor) if temp_sensor else None
        trv_state = self.hass.states.get(trv_entity) if trv_entity else None
        valve_state = self.hass.states.get(trv_valve_sensor) if trv_valve_sensor else None

        temp = as_float_state(temp_state)
        source = "temperature_sensor" if temp is not None else None
        temp_source_state = temp_state if temp is not None else None

        if temp is None and trv_state is not None:
            temp = attr_float(trv_state, TEMP_ATTR_KEYS)
            if temp is not None:
                source = "trv_temperature"
                temp_source_state = trv_state

        now_utc = datetime.now(timezone.utc)
        stale_limit_s = int(cfg.get("sensor_stale_seconds", DEFAULT_SENSOR_STALE_SECONDS))
        temp_age_s = state_age_seconds(temp_source_state, now_utc) if temp is not None else None
        sensor_stale = bool(temp is not None and temp_age_s is not None and temp_age_s > stale_limit_s)
        sensor_age = format_hhmmss(temp_age_s) if temp_age_s is not None else None
        sensor_status = "stale" if sensor_stale else ("ok" if temp is not None else "missing")
        last_temperature_update = state_last_updated_iso(temp_source_state) if temp_source_state is not None else None

        trv_target = climate_target(trv_state)
        valve_pct = as_float_state(valve_state)
        if valve_pct is None:
            valve_pct = attr_float(trv_state, VALVE_ATTR_KEYS)
        if valve_pct is not None and 0 <= valve_pct <= 1:
            valve_pct *= 100

        trv_open_enough = True
        if valve_pct is not None:
            trv_open_enough = valve_pct >= 20
        if trv_target is not None and temp is not None:
            trv_open_enough = trv_open_enough and temp < trv_target - 0.1

        if temp is not None and not sensor_stale:
            model = self._rate_model(name)
            model.observe(temp, outdoor_c, self._current_boiler_on(), time.time(), cfg["weather_compensation"])
            rates = model.rates()
            pred_on = predicted_temperature(temp, outdoor_c, rates, True, horizon_hours, cfg["weather_compensation"])
            pred_off = predicted_temperature(temp, outdoor_c, rates, False, horizon_hours, cfg["weather_compensation"])
            too_hot_now = temp >= target + float(cfg["safety_margin_c"])
            too_hot_soon = pred_on >= target + 0.15
            heat_demand = temp < target - 0.3 and pred_off < target - 0.1 and not too_hot_soon and trv_open_enough
            return RoomStatus(name=name, available=True, source=source, mode="day" if room_daytime else "night", day_start=room_day_start, night_start=room_night_start, current_c=round(temp, 2), target_c=round(target, 2),
                              predicted_if_boiler_on_c=round(pred_on, 2), predicted_if_boiler_off_c=round(pred_off, 2),
                              prediction_delta_c=round(pred_on - pred_off, 2),
                              trv_target_c=round(trv_target, 2) if trv_target is not None else None,
                              trv_valve_percent=round(valve_pct, 1) if valve_pct is not None else None,
                              trv_open_enough=trv_open_enough, heat_demand=heat_demand,
                              valve_only_demand=False, too_hot_now=too_hot_now, too_hot_soon=too_hot_soon,
                              learned_heat_rate_c_per_hour=round(model.heat_rate_c_per_hour, 3),
                              learned_cool_rate_c_per_hour_at_0c=round(model.cool_rate_c_per_hour_at_0c, 3),
                              heat_samples=model.heat_samples, cool_samples=model.cool_samples,
                              heat_learning_confidence=model.heat_confidence(),
                              cool_learning_confidence=model.cool_confidence(),
                              heat_rate_stddev_c_per_hour=round(model.heat_stddev(), 3) if model.heat_stddev() is not None else None,
                              cool_rate_stddev_c_per_hour_at_0c=round(model.cool_stddev(), 3) if model.cool_stddev() is not None else None,
                              last_heat_update=model.last_heat_update_iso(),
                              last_cool_update=model.last_cool_update_iso(),
                              sensor_age=sensor_age, sensor_age_s=temp_age_s,
                              sensor_stale=False, sensor_status=sensor_status,
                              last_temperature_update=last_temperature_update)

        valve_only_demand = False
        if not sensor_stale:
            if valve_pct is not None:
                valve_only_demand = valve_pct >= 30
            elif trv_state is not None:
                valve_only_demand = hvac_action_demands_heat(trv_state)

        fallback_source = "stale_temperature" if sensor_stale else ("valve_only" if valve_only_demand else "no_temperature")
        fallback_reason = "temperature sensor stale; prediction, learning and room demand disabled" if sensor_stale else ("valve-only room; no prediction/overheat safety" if valve_only_demand else "temperature unavailable")

        return RoomStatus(name=name, available=bool(trv_state or valve_state), source=fallback_source,
                          mode="day" if room_daytime else "night", day_start=room_day_start, night_start=room_night_start,
                          current_c=round(temp, 2) if temp is not None else None, target_c=round(target, 2), predicted_if_boiler_on_c=None, predicted_if_boiler_off_c=None,
                          prediction_delta_c=None, trv_target_c=round(trv_target, 2) if trv_target is not None else None,
                          trv_valve_percent=round(valve_pct, 1) if valve_pct is not None else None,
                          trv_open_enough=True, heat_demand=valve_only_demand, valve_only_demand=valve_only_demand,
                          too_hot_now=False, too_hot_soon=False,
                          reason=fallback_reason,
                          sensor_age=sensor_age, sensor_age_s=temp_age_s,
                          sensor_stale=sensor_stale, sensor_status=sensor_status,
                          last_temperature_update=last_temperature_update)

    @staticmethod
    def _controller_health(statuses: list[RoomStatus], stale_rooms: int) -> str:
        total_rooms = len(statuses)
        if total_rooms and stale_rooms > total_rooms / 2:
            return "degraded"
        if stale_rooms:
            return "warning"
        if any(
            r.heat_learning_confidence == "low" or r.cool_learning_confidence == "low"
            for r in statuses
            if r.available and not r.sensor_stale
        ):
            return "learning"
        return "healthy"

    def _current_boiler_on(self) -> bool:
        boiler_control = self.entry.options["boiler_switch"]
        boiler_state = self.hass.states.get(boiler_control)
        return self._boiler_entity_is_on(boiler_control, boiler_state)

    def _rate_model(self, room_name: str) -> LearnedRoomModel:
        if room_name not in self._rate_models:
            self._rate_models[room_name] = LearnedRoomModel()
        return self._rate_models[room_name]

    async def _async_load_rate_models(self) -> None:
        if self._rates_loaded:
            return
        self._rates_loaded = True
        stored = await self._rate_store.async_load() or {}
        if not isinstance(stored, dict):
            stored = {}
        self._rate_models = {name: LearnedRoomModel.from_storage(data) for name, data in stored.items() if isinstance(data, dict)}

    async def _async_save_rate_models_if_needed(self) -> None:
        now_ts = time.time()
        dirty = any(model.dirty for model in self._rate_models.values())
        if not dirty:
            return
        # Limit flash/disk writes. The values are still used immediately in memory.
        # Five minutes keeps confidence/sample counters robust across Home Assistant
        # restarts without writing on every coordinator refresh.
        if now_ts - self._last_rate_save_ts < RATE_SAVE_MIN_INTERVAL_SECONDS:
            return
        data = {name: model.to_storage() for name, model in self._rate_models.items()}
        try:
            await self._rate_store.async_save(data)
            self._last_rate_save_ts = now_ts
            for model in self._rate_models.values():
                model.dirty = False
        except Exception:
            _LOGGER.exception("Failed to save learned Boiler MPC room rates")

    async def _apply_boiler_state(self, boiler_control: str, wanted_on: bool, actual_on: bool, reason: str, cfg: dict):
        now_ts = time.time()
        elapsed = now_ts - self.last_change_ts if self.last_change_ts else 999999

        min_off = int(cfg["min_off_seconds"])
        min_on = int(cfg["min_on_seconds"])
        max_on = int(cfg["max_on_seconds"])

        boiler_state = self.hass.states.get(boiler_control)
        if not state_is_available(boiler_state):
            # Do not start or advance anti-cycle timers from a guessed OFF value
            # while the configured boiler entity is missing/unavailable. This is
            # only a reporting/control block; startup safety will retry on the
            # next coordinator update.
            elapsed_for_display = now_ts - self.last_change_ts if self.last_change_ts else 0
            anti_cycle = {
                "state": "boiler_unavailable",
                "block_reason": "boiler_entity_unavailable",
                "last_boiler_change": ts_to_local_iso(self.last_change_ts) if self.last_change_ts else None,
                "boiler_state_duration_s": int(elapsed_for_display),
                "boiler_state_duration": format_hhmmss(elapsed_for_display),
                "min_on_remaining_s": 0,
                "min_on_remaining": "00:00:00",
                "min_off_remaining_s": 0,
                "min_off_remaining": "00:00:00",
                "max_on_remaining_s": 0,
                "max_on_remaining": "00:00:00",
                "next_allowed_change_at": None,
                "next_allowed_change_in_s": 0,
                "next_allowed_change_in": "00:00:00",
                "boiler_entity_state": state_value(boiler_state) or "missing",
            }
            return actual_on, "Boiler control entity unavailable", anti_cycle

        if self.last_command is None:
            # On restart/reload we do not know when the physical boiler last
            # changed state. Do not create a fake fresh min-on/min-off lockout.
            self.last_command = actual_on
            self.last_change_ts = now_ts - (min_on if actual_on else min_off)
            elapsed = now_ts - self.last_change_ts
        elif actual_on != self.last_command:
            self.last_command = actual_on
            self.last_change_ts = now_ts
            elapsed = 0

        min_on_remaining_s = max(0, min_on - int(elapsed)) if actual_on else 0
        min_off_remaining_s = max(0, min_off - int(elapsed)) if not actual_on else 0
        max_on_remaining_s = max(0, max_on - int(elapsed)) if actual_on else 0

        final_reason = reason
        block_reason = None
        state = "free"
        next_allowed_change_ts = None

        if wanted_on != actual_on:
            if wanted_on and elapsed < min_off:
                wanted_on = False
                block_reason = "min_off_time"
                state = "blocked"
                next_allowed_change_ts = self.last_change_ts + min_off
                final_reason = f"OFF: min off time, {format_hhmmss(min_off_remaining_s)} remaining"
            elif not wanted_on and actual_on and elapsed < min_on:
                wanted_on = True
                block_reason = "min_on_time"
                state = "blocked"
                next_allowed_change_ts = self.last_change_ts + min_on
                final_reason = f"ON: min on time, {format_hhmmss(min_on_remaining_s)} remaining"

        if actual_on and elapsed > max_on:
            wanted_on = False
            block_reason = "max_on_time"
            state = "forced_off"
            final_reason = "OFF: max on time reached"

        actual_after = actual_on
        if wanted_on != actual_on:
            if await self._set_boiler_entity(boiler_control, wanted_on, cfg):
                actual_after = wanted_on
                self.last_command = wanted_on
                self.last_change_ts = now_ts
                elapsed = 0
                min_on_remaining_s = min_on if wanted_on else 0
                min_off_remaining_s = min_off if not wanted_on else 0
                max_on_remaining_s = max_on if wanted_on else 0
                next_allowed_change_ts = self.last_change_ts + (min_on if wanted_on else min_off)
            else:
                block_reason = "boiler_unavailable"
                state = "blocked"
                final_reason = "Command skipped: boiler entity unavailable"

        anti_cycle = {
            "state": state,
            "block_reason": block_reason,
            "last_boiler_change": ts_to_local_iso(self.last_change_ts),
            "boiler_state_duration_s": int(elapsed),
            "boiler_state_duration": format_hhmmss(elapsed),
            "min_on_remaining_s": min_on_remaining_s,
            "min_on_remaining": format_hhmmss(min_on_remaining_s),
            "min_off_remaining_s": min_off_remaining_s,
            "min_off_remaining": format_hhmmss(min_off_remaining_s),
            "max_on_remaining_s": max_on_remaining_s,
            "max_on_remaining": format_hhmmss(max_on_remaining_s),
            "next_allowed_change_at": ts_to_local_iso(next_allowed_change_ts),
            "next_allowed_change_in_s": max(0, int(next_allowed_change_ts - now_ts)) if next_allowed_change_ts else 0,
            "next_allowed_change_in": format_hhmmss(max(0, int(next_allowed_change_ts - now_ts))) if next_allowed_change_ts else "00:00:00",
        }

        return actual_after, final_reason, anti_cycle

    def _boiler_entity_is_on(self, entity_id: str, state) -> bool:
        if not state_is_available(state):
            return False
        domain = entity_id.split(".", 1)[0]
        if domain == "switch":
            return state.state == "on"
        if domain == "climate":
            # Important: for climate boiler/receiver entities, hvac mode "heat"
            # means the receiver is allowed to heat, not that the boiler relay is
            # physically firing. Using state == "heat" caused the dashboard to
            # show Boiler ON even when the real receiver/boiler was OFF.
            # Prefer real action/running attributes only. If they are missing,
            # treat the boiler as OFF rather than creating a false ON state.
            if state.attributes.get("hvac_action") == "heating":
                return True
            if state.attributes.get("running_state") in ("heat", "heating", "heat_state_on", "on"):
                return True
            return False
        return state.state == "on"

    async def _set_boiler_entity(self, entity_id: str, turn_on: bool, cfg: dict, blocking: bool = False) -> bool:
        state = self.hass.states.get(entity_id)
        if not state_is_available(state):
            _LOGGER.debug("Skipping boiler command because %s is not available", entity_id)
            return False

        domain = entity_id.split(".", 1)[0]
        if domain == "switch":
            await self.hass.services.async_call(
                "switch",
                "turn_on" if turn_on else "turn_off",
                {"entity_id": entity_id},
                blocking=blocking,
            )
            return True

        if domain == "climate":
            # For Hive Local Thermostat / SLR1c climate entities:
            # - ON: set high setpoint, then heat mode
            # - OFF: set low setpoint, then off mode
            # Guard against startup timing where the climate entity exists in
            # config but is still unavailable, and never send out-of-range values.
            setpoint = float(cfg.get("boiler_heat_setpoint_c", 30.0) if turn_on else cfg.get("boiler_off_setpoint_c", 5.0))
            setpoint = clamp(setpoint, 4.0, 35.0)

            await self.hass.services.async_call(
                "climate",
                "set_temperature",
                {
                    "entity_id": entity_id,
                    "temperature": setpoint,
                },
                blocking=blocking,
            )

            await self.hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": entity_id, "hvac_mode": "heat" if turn_on else "off"},
                blocking=blocking,
            )
            return True

        raise ValueError(f"Unsupported boiler control entity domain: {domain}")

    async def _sync_room_trv_setpoints(self, cfg: dict, now: datetime) -> None:
        """Push each room's active target into its TRV when safe.

        TRV control is optional per room. Rooms can define their own min/max
        setpoint limits so the MPC cannot write unsafe values, cannot write 0°C,
        and cannot override room-specific comfort limits.
        """
        for room in cfg.get("rooms", []):
            trv_entity = (room.get("trv_entity") or "").strip()

            # If no TRV entity is configured, TRV sync is automatically disabled.
            # This avoids invalid combinations such as trv_entity="" with
            # trv_sync_enabled=true and keeps room config simpler.
            if not trv_entity:
                continue

            if room.get("trv_sync_enabled", True) is False:
                continue

            if not trv_entity.startswith("climate."):
                continue

            trv_state = self.hass.states.get(trv_entity)
            if not state_is_available(trv_state):
                _LOGGER.debug("Skipping TRV sync because %s is not available", trv_entity)
                continue

            room_day_start = room.get("day_start") or cfg["day_start"]
            room_night_start = room.get("night_start") or cfg["night_start"]
            room_daytime = is_daytime(now, room_day_start, room_night_start)

            target = as_float_value(room["day_target_c"] if room_daytime else room["night_target_c"])
            if target is None or target <= 0:
                _LOGGER.debug("Skipping TRV sync for %s because target is invalid: %s", trv_entity, target)
                continue

            min_limit = as_float_value(room.get("trv_min_setpoint_c"))
            max_limit = as_float_value(room.get("trv_max_setpoint_c"))

            if min_limit is None:
                min_limit = 4.0
            if max_limit is None:
                max_limit = 35.0

            min_limit = clamp(min_limit, 4.0, 35.0)
            max_limit = clamp(max_limit, 4.0, 35.0)

            if min_limit > max_limit:
                _LOGGER.warning(
                    "Skipping TRV sync for %s because min limit %.1f is greater than max limit %.1f",
                    trv_entity,
                    min_limit,
                    max_limit,
                )
                continue

            target = clamp(target, min_limit, max_limit)

            # If the room is already above its target plus safety margin, move the
            # TRV down to the configured minimum limit. This closes/reduces the
            # radiator without ever sending an invalid 0°C setpoint.
            temp_sensor = room.get("temperature_sensor") or None
            temp_state = self.hass.states.get(temp_sensor) if temp_sensor else None
            room_temp = as_float_state(temp_state)
            if room_temp is None:
                room_temp = attr_float(trv_state, TEMP_ATTR_KEYS)

            if room_temp is not None and room_temp >= target + float(cfg.get("safety_margin_c", 0.7)):
                target = min_limit

            target = clamp(target, 4.0, 35.0)
            if target <= 0:
                _LOGGER.debug("Skipping TRV sync for %s because clamped target is invalid: %s", trv_entity, target)
                continue

            await self.hass.services.async_call(
                "climate",
                "set_temperature",
                {
                    "entity_id": trv_entity,
                    "temperature": round(target, 1),
                },
                blocking=False,
            )

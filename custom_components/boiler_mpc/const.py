DOMAIN = "boiler_mpc"

DEFAULT_NAME = "Boiler MPC"
DEFAULT_SCAN_INTERVAL = 300

CONF_BOILER_SWITCH = "boiler_switch"
CONF_OUTDOOR_SENSOR = "outdoor_sensor"
CONF_ROOMS = "rooms"
CONF_DAY_START = "day_start"
CONF_NIGHT_START = "night_start"
CONF_PREDICTION_MINUTES = "prediction_minutes"
CONF_MIN_ON_SECONDS = "min_on_seconds"
CONF_MIN_OFF_SECONDS = "min_off_seconds"
CONF_MAX_ON_SECONDS = "max_on_seconds"
CONF_SAFETY_MARGIN_C = "safety_margin_c"
CONF_WEATHER_COMPENSATION = "weather_compensation"
CONF_CONTROLLER_ENABLED = "controller_enabled"

PLATFORMS = ["sensor", "binary_sensor", "switch"]

"""Constants for the Perific Meter integration."""

from datetime import timedelta

DOMAIN = "perific_meter"

API_BASE_URL = "https://api.enegic.com"
APP_ORIGIN = "https://app.perific.com"

CONF_ITEM_ID = "item_id"
CONF_NOMINAL_VOLTAGE = "nominal_voltage"
CONF_POWER_FACTOR = "power_factor"
CONF_NIBE_ELPATRON_ENTITY = "nibe_elpatron_entity"
CONF_PRICE_AREA = "price_area"
CONF_CURRENCY = "currency"

DEFAULT_NOMINAL_VOLTAGE = 230.0
DEFAULT_POWER_FACTOR = 1.0
DEFAULT_PRICE_AREA = "SE3"
DEFAULT_CURRENCY = "SEK"
DEFAULT_SCAN_INTERVAL = timedelta(seconds=30)

ATTR_ITEM_ID = "item_id"
ATTR_PHASE = "phase"

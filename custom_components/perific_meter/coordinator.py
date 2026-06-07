"""Data coordinator for the Perific Meter integration."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    PerificApiClient,
    PerificApiError,
    extract_latest_phase_packet,
    extract_phase_energy_kwh,
)
from .const import (
    CONF_CURRENCY,
    CONF_ITEM_ID,
    CONF_NIBE_ELPATRON_ENTITY,
    CONF_NOMINAL_VOLTAGE,
    CONF_POWER_FACTOR,
    CONF_PRICE_AREA,
    DEFAULT_CURRENCY,
    DEFAULT_NOMINAL_VOLTAGE,
    DEFAULT_POWER_FACTOR,
    DEFAULT_PRICE_AREA,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

_INVALID_STATES = {STATE_UNAVAILABLE, STATE_UNKNOWN, None}


@dataclass(slots=True)
class PerificData:
    """Latest Perific data used by entities."""

    phase_packet: dict[str, Any] | None
    nominal_voltage: float
    power_factor: float
    phase_power: list[float | None] = field(default_factory=lambda: [None, None, None])
    total_power: float | None = None
    elpatron_power: float | None = None
    household_power: float | None = None
    # Energy from hardware counters (cumulative kWh since device install)
    phase_energy_kwh: list[float | None] = field(default_factory=lambda: [None, None, None])
    total_energy_kwh: float | None = None
    spot_price: float | None = None
    avg_spot_price: float | None = None
    spot_prices_today: list[dict[str, Any]] = field(default_factory=list)
    total_cost_per_hour: float | None = None
    household_cost_per_hour: float | None = None
    cost_today: float | None = None


def _get_option(entry: ConfigEntry, key: str, default: Any) -> Any:
    """Get a value from options, falling back to data, then default."""

    return entry.options.get(key, entry.data.get(key, default))


class PerificDataUpdateCoordinator(DataUpdateCoordinator[PerificData]):
    """Coordinator that fetches Perific phase data."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: PerificApiClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=DEFAULT_SCAN_INTERVAL,
            config_entry=entry,
        )
        self.client = client
        self._spot_prices: list[dict[str, Any]] = []
        self._spot_prices_date: str | None = None
        # Phase energy cache (fetched every 5 min via /getphasedata)
        self._phase_energy_kwh: list[float | None] = [None, None, None]
        self._total_energy_kwh: float | None = None
        self._energy_last_fetched: datetime | None = None
        self._cost_today: float | None = None

    async def _async_update_data(self) -> PerificData:
        item_id = self.config_entry.data[CONF_ITEM_ID]
        nominal_voltage = float(
            _get_option(self.config_entry, CONF_NOMINAL_VOLTAGE, DEFAULT_NOMINAL_VOLTAGE)
        )
        power_factor = float(
            _get_option(self.config_entry, CONF_POWER_FACTOR, DEFAULT_POWER_FACTOR)
        )

        try:
            overview = await self.client.async_get_account_overview()
        except PerificApiError as err:
            raise UpdateFailed(str(err)) from err

        now = datetime.now(tz=timezone.utc)
        local_now = dt_util.now()

        # Fetch spot prices (refresh once per day)
        price_area = str(
            _get_option(self.config_entry, CONF_PRICE_AREA, DEFAULT_PRICE_AREA)
        )
        currency = str(
            _get_option(self.config_entry, CONF_CURRENCY, DEFAULT_CURRENCY)
        )
        today_str = local_now.strftime("%Y-%m-%d")
        if self._spot_prices_date != today_str or not self._spot_prices:
            try:
                tomorrow = (local_now + timedelta(days=1)).strftime("%Y-%m-%d")
                self._spot_prices = await self.client.async_get_spot_prices(
                    today_str, tomorrow, area=price_area, currency=currency
                )
                self._spot_prices_date = today_str
            except PerificApiError:
                _LOGGER.debug("Failed to fetch spot prices, using cached data")

        # Fetch energy data from hardware counters (every 5 minutes)
        if (
            self._energy_last_fetched is None
            or (now - self._energy_last_fetched).total_seconds() >= 300
        ):
            try:
                # Request today's hourly data; the latest qmax gives cumulative energy
                start_of_day = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
                phase_data = await self.client.async_get_phase_data(
                    item_id,
                    start_of_day,
                    local_now,
                    resolution="Hour",
                    timezone=str(self.hass.config.time_zone),
                )
                energy = extract_phase_energy_kwh(phase_data, nominal_voltage)
                if energy is not None and len(energy) >= 3:
                    self._phase_energy_kwh = [round(e, 4) for e in energy]
                    self._total_energy_kwh = round(sum(energy), 4)
                # Calculate cost today from hourly energy deltas × spot prices
                self._cost_today = _calculate_cost_today(
                    phase_data, self._spot_prices, nominal_voltage
                )
                self._energy_last_fetched = now
            except PerificApiError:
                _LOGGER.debug("Failed to fetch phase energy data")

        phase_packet = extract_latest_phase_packet(overview, item_id)

        # Calculate per-phase and total power from instantaneous current
        phase_power: list[float | None] = [None, None, None]
        total_power: float | None = None
        currents = (phase_packet or {}).get("data", {}).get("iavg", [])
        if len(currents) >= 3:
            for i in range(3):
                phase_power[i] = round(
                    float(currents[i]) * nominal_voltage * power_factor, 1
                )
            total_power = round(sum(p for p in phase_power if p is not None), 1)

        # Read external entity states
        elpatron_power = self._read_entity_state(CONF_NIBE_ELPATRON_ENTITY)

        # Derive household power (total minus elpatron)
        household_power: float | None = None
        if total_power is not None:
            subtracted = 0.0
            if elpatron_power is not None:
                subtracted += elpatron_power
            household_power = round(max(0.0, total_power - subtracted), 1)

        # Spot price for current hour and cost calculation
        spot_price = _find_current_spot_price(self._spot_prices, local_now)
        avg_spot_price = _find_avg_spot_price(self._spot_prices)
        total_cost: float | None = None
        household_cost: float | None = None
        if spot_price is not None:
            if total_power is not None:
                # price is öre/kWh → SEK/kWh = price/100, cost per hour = power_kW × price_sek
                total_cost = round(total_power / 1000.0 * spot_price / 100.0, 2)
            if household_power is not None:
                household_cost = round(
                    household_power / 1000.0 * spot_price / 100.0, 2
                )

        return PerificData(
            phase_packet=phase_packet,
            nominal_voltage=nominal_voltage,
            power_factor=power_factor,
            phase_power=phase_power,
            total_power=total_power,
            elpatron_power=elpatron_power,
            household_power=household_power,
            phase_energy_kwh=list(self._phase_energy_kwh),
            total_energy_kwh=self._total_energy_kwh,
            spot_price=spot_price,
            avg_spot_price=avg_spot_price,
            spot_prices_today=self._spot_prices,
            total_cost_per_hour=total_cost,
            household_cost_per_hour=household_cost,
            cost_today=self._cost_today,
        )

    def _read_entity_state(self, conf_key: str) -> float | None:
        """Read a numeric state from an external HA entity."""

        entity_id = self.config_entry.options.get(conf_key, "")
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in _INVALID_STATES:
            return None
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return None


def _find_current_spot_price(
    prices: list[dict[str, Any]], now: datetime
) -> float | None:
    """Find the spot price for the current hour.

    The API returns entries like:
    {"Date": "2026-05-10T00:00:00", "Area": "SE3", "Currency": "SEK",
     "JsonPrices": "{\"prices\":[p0,p1,...,p23],\"average\":avg}"}
    Prices from the API are in SEK/MWh.  We convert to öre/kWh (÷ 10).
    """

    if not prices:
        return None

    current_hour = now.hour

    for entry in prices:
        price_data = _parse_json_prices(entry)
        if price_data is None:
            continue
        hourly = price_data.get("prices", [])
        if current_hour < len(hourly):
            # API returns SEK/MWh → convert to öre/kWh (÷ 10)
            return round(float(hourly[current_hour]) / 10.0, 2)

    return None


def _find_avg_spot_price(prices: list[dict[str, Any]]) -> float | None:
    """Return today's average spot price in öre/kWh."""

    if not prices:
        return None

    for entry in prices:
        price_data = _parse_json_prices(entry)
        if price_data is None:
            continue
        avg = price_data.get("average")
        if avg is not None:
            # API returns SEK/MWh → convert to öre/kWh (÷ 10)
            return round(float(avg) / 10.0, 2)

    return None


def _calculate_cost_today(
    phase_data: list[dict[str, Any]],
    spot_prices: list[dict[str, Any]],
    nominal_voltage: float,
) -> float | None:
    """Calculate accumulated electricity cost for today in SEK.

    Uses hourly energy deltas from hardware counters multiplied by
    the corresponding hourly spot price.
    """

    hourly_prices = _extract_hourly_prices(spot_prices)
    if not hourly_prices:
        return None

    entries = phase_data[0].get("data") if phase_data else None
    if not entries or not isinstance(entries, list) or len(entries) < 2:
        return None

    factor = nominal_voltage / 1000.0 / 3600.0 / 1000.0  # mAs → kWh
    total_cost = 0.0

    for i in range(1, len(entries)):
        prev_qmax = (entries[i - 1].get("data") or {}).get("qmax", [])
        curr_qmax = (entries[i].get("data") or {}).get("qmax", [])
        if len(prev_qmax) < 3 or len(curr_qmax) < 3:
            continue

        delta_kwh = sum(
            (float(curr_qmax[j]) - float(prev_qmax[j])) * factor
            for j in range(3)
        )

        # Entry i covers the transition from hour i-1 to hour i
        hour_idx = i - 1
        if hour_idx < len(hourly_prices) and delta_kwh > 0:
            total_cost += delta_kwh * hourly_prices[hour_idx] / 100.0

    return round(total_cost, 2)


def _extract_hourly_prices(
    spot_prices: list[dict[str, Any]],
) -> list[float] | None:
    """Extract the 24 hourly prices (öre/kWh) from the spot price response."""

    if not spot_prices:
        return None
    for entry in spot_prices:
        price_data = _parse_json_prices(entry)
        if price_data is None:
            continue
        raw = price_data.get("prices", [])
        if raw:
            # API returns SEK/MWh → öre/kWh (÷ 10)
            return [float(p) / 10.0 for p in raw]
    return None


def _parse_json_prices(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Parse the JsonPrices field from a spot price entry."""

    raw = entry.get("JsonPrices")
    if not raw:
        return None
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return None


def packet_timestamp(packet: dict[str, Any] | None) -> datetime | None:
    """Return a packet timestamp as a UTC datetime when available."""

    if not packet:
        return None
    timestamp = packet.get("ts")
    if isinstance(timestamp, int | float):
        return datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc)
    return None

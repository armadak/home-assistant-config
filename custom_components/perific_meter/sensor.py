"""Sensors for the Perific Meter integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import ATTR_ITEM_ID, ATTR_PHASE, CONF_NIBE_ELPATRON_ENTITY, DOMAIN
from .coordinator import PerificData, PerificDataUpdateCoordinator, packet_timestamp

_LOGGER = logging.getLogger(__name__)

PHASES = (("l1", 0), ("l2", 1), ("l3", 2))


@dataclass(frozen=True, kw_only=True)
class PerificSensorEntityDescription(SensorEntityDescription):
    """Description for a Perific sensor."""

    value_fn: Callable[[PerificData], float | int | str | None]
    phase: str | None = None
    needs_external: str | None = None


def _phase_current(index: int) -> Callable[[PerificData], float | None]:
    def value_fn(data: PerificData) -> float | None:
        values = (data.phase_packet or {}).get("data", {}).get("iavg", [])
        return float(values[index]) if len(values) > index else None

    return value_fn


def _phase_power(index: int) -> Callable[[PerificData], float | None]:
    def value_fn(data: PerificData) -> float | None:
        return data.phase_power[index]

    return value_fn


def _total_power(data: PerificData) -> float | None:
    return data.total_power


def _phase_energy(index: int) -> Callable[[PerificData], float | None]:
    def value_fn(data: PerificData) -> float | None:
        return data.phase_energy_kwh[index]

    return value_fn


def _total_energy(data: PerificData) -> float | None:
    return data.total_energy_kwh


def _elpatron_power(data: PerificData) -> float | None:
    return data.elpatron_power


def _household_power(data: PerificData) -> float | None:
    return data.household_power


def _spot_price(data: PerificData) -> float | None:
    return data.spot_price


def _avg_spot_price(data: PerificData) -> float | None:
    return data.avg_spot_price


def _total_cost(data: PerificData) -> float | None:
    return data.total_cost_per_hour


def _household_cost(data: PerificData) -> float | None:
    return data.household_cost_per_hour


def _cost_today(data: PerificData) -> float | None:
    return data.cost_today


# --- Sensor descriptions ---

SENSOR_DESCRIPTIONS: tuple[PerificSensorEntityDescription, ...] = tuple(
    # Phase current sensors
    [
        PerificSensorEntityDescription(
            key=f"{phase}_current",
            translation_key=f"{phase}_current",
            device_class=SensorDeviceClass.CURRENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_phase_current(index),
            phase=phase.upper(),
        )
        for phase, index in PHASES
    ]
    # Phase power sensors
    + [
        PerificSensorEntityDescription(
            key=f"{phase}_power",
            translation_key=f"{phase}_power",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_phase_power(index),
            phase=phase.upper(),
        )
        for phase, index in PHASES
    ]
    # Total power sensor
    + [
        PerificSensorEntityDescription(
            key="total_power",
            translation_key="total_power",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_total_power,
        )
    ]
    # Phase energy sensors (from hardware counters)
    + [
        PerificSensorEntityDescription(
            key=f"{phase}_energy",
            translation_key=f"{phase}_energy",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            state_class=SensorStateClass.TOTAL_INCREASING,
            value_fn=_phase_energy(index),
            phase=phase.upper(),
        )
        for phase, index in PHASES
    ]
    # Total energy sensor (from hardware counters)
    + [
        PerificSensorEntityDescription(
            key="total_energy",
            translation_key="total_energy",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            state_class=SensorStateClass.TOTAL_INCREASING,
            value_fn=_total_energy,
        )
    ]
    # External power readout sensors
    + [
        PerificSensorEntityDescription(
            key="elpatron_power",
            translation_key="elpatron_power",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_elpatron_power,
            needs_external=CONF_NIBE_ELPATRON_ENTITY,
        ),
    ]
    # Derived household sensors
    + [
        PerificSensorEntityDescription(
            key="household_power",
            translation_key="household_power",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_household_power,
        ),
    ]
    # Spot price and cost sensors
    + [
        PerificSensorEntityDescription(
            key="spot_price",
            translation_key="spot_price",
            native_unit_of_measurement="öre/kWh",
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_spot_price,
            icon="mdi:currency-usd",
        ),
        PerificSensorEntityDescription(
            key="avg_spot_price",
            translation_key="avg_spot_price",
            native_unit_of_measurement="öre/kWh",
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_avg_spot_price,
            icon="mdi:chart-line-variant",
        ),
        PerificSensorEntityDescription(
            key="total_cost_per_hour",
            translation_key="total_cost_per_hour",
            native_unit_of_measurement="SEK/h",
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_total_cost,
            icon="mdi:cash",
        ),
        PerificSensorEntityDescription(
            key="household_cost_per_hour",
            translation_key="household_cost_per_hour",
            native_unit_of_measurement="SEK/h",
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_household_cost,
            icon="mdi:home-currency-usd",
        ),
        PerificSensorEntityDescription(
            key="cost_today",
            translation_key="cost_today",
            native_unit_of_measurement="SEK",
            state_class=SensorStateClass.TOTAL,
            value_fn=_cost_today,
            icon="mdi:cash-clock",
        ),
    ]
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Perific sensors."""

    coordinator: PerificDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[PerificSensor] = []
    for description in SENSOR_DESCRIPTIONS:
        if description.needs_external:
            entity_id = entry.options.get(description.needs_external, "")
            if not entity_id:
                continue
        entities.append(PerificSensor(coordinator, entry, description))

    async_add_entities(entities)


class PerificSensor(
    CoordinatorEntity[PerificDataUpdateCoordinator], SensorEntity
):
    """A Perific sensor entity."""

    entity_description: PerificSensorEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: PerificDataUpdateCoordinator,
        entry: ConfigEntry,
        description: PerificSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._entry = entry
        self._attr_unique_id = f"{entry.data['item_id']}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(entry.data["item_id"]))},
            manufacturer="Perific",
            name=entry.title,
            model="Enegic Phase Current Sensor",
        )

    @property
    def native_value(self) -> float | int | str | None:
        """Return the current sensor value."""

        if not self.coordinator.data or not self.coordinator.data.phase_packet:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def last_reset(self) -> datetime | None:
        """Return the time when the sensor was last reset (for TOTAL sensors)."""

        if self.entity_description.state_class == SensorStateClass.TOTAL:
            now = dt_util.now()
            return now.replace(hour=0, minute=0, second=0, microsecond=0)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra sensor attributes."""

        attrs: dict[str, Any] = {ATTR_ITEM_ID: self._entry.data["item_id"]}
        if self.entity_description.phase:
            attrs[ATTR_PHASE] = self.entity_description.phase

        if self.coordinator.data and self.coordinator.data.phase_packet:
            timestamp = packet_timestamp(self.coordinator.data.phase_packet)
            if timestamp is not None:
                attrs["packet_timestamp"] = timestamp.isoformat()

        return attrs

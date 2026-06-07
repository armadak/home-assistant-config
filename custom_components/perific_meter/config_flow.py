"""Config flow for Perific Meter."""

from __future__ import annotations

from typing import Any

from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import voluptuous as vol

from .api import (
    PerificApiClient,
    PerificApiError,
    PerificAuthError,
    find_phase_item,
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
    DOMAIN,
)


async def _validate_input(
    hass: HomeAssistant, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Validate credentials and discover the first phase sensor."""

    client = PerificApiClient(
        async_get_clientsession(hass),
        user_input[CONF_USERNAME],
        user_input[CONF_PASSWORD],
    )
    await client.async_authenticate()
    overview = await client.async_get_account_overview()

    phase_item = find_phase_item(overview)
    if phase_item is None:
        raise ValueError("no_phase_sensor")

    return {
        CONF_ITEM_ID: phase_item.item_id,
        "title": phase_item.name or "Perific Meter",
    }


class PerificMeterConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Perific Meter."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the initial step."""

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                info = await _validate_input(self.hass, user_input)
            except PerificAuthError:
                errors["base"] = "invalid_auth"
            except PerificApiError:
                errors["base"] = "cannot_connect"
            except ValueError:
                errors["base"] = "no_phase_sensor"
            else:
                await self.async_set_unique_id(str(info[CONF_ITEM_ID]))
                self._abort_if_unique_id_configured()

                data = {
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_ITEM_ID: info[CONF_ITEM_ID],
                    CONF_NOMINAL_VOLTAGE: user_input[CONF_NOMINAL_VOLTAGE],
                    CONF_POWER_FACTOR: user_input[CONF_POWER_FACTOR],
                }

                return self.async_create_entry(title=info["title"], data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME): str,
                    vol.Required(CONF_PASSWORD): str,
                    vol.Optional(
                        CONF_NOMINAL_VOLTAGE, default=DEFAULT_NOMINAL_VOLTAGE
                    ): vol.Coerce(float),
                    vol.Optional(
                        CONF_POWER_FACTOR, default=DEFAULT_POWER_FACTOR
                    ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=1.0)),
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> PerificMeterOptionsFlow:
        """Return the options flow handler."""

        return PerificMeterOptionsFlow()


class PerificMeterOptionsFlow(config_entries.OptionsFlow):
    """Handle options for Perific Meter."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Manage the options."""

        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current = self.config_entry.options
        data = self.config_entry.data

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_NOMINAL_VOLTAGE,
                        default=current.get(
                            CONF_NOMINAL_VOLTAGE,
                            data.get(CONF_NOMINAL_VOLTAGE, DEFAULT_NOMINAL_VOLTAGE),
                        ),
                    ): vol.Coerce(float),
                    vol.Optional(
                        CONF_POWER_FACTOR,
                        default=current.get(
                            CONF_POWER_FACTOR,
                            data.get(CONF_POWER_FACTOR, DEFAULT_POWER_FACTOR),
                        ),
                    ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=1.0)),
                    vol.Optional(
                        CONF_NIBE_ELPATRON_ENTITY,
                        description={
                            "suggested_value": current.get(
                                CONF_NIBE_ELPATRON_ENTITY, ""
                            )
                        },
                    ): str,
                    vol.Optional(
                        CONF_PRICE_AREA,
                        default=current.get(
                            CONF_PRICE_AREA, DEFAULT_PRICE_AREA
                        ),
                    ): vol.In(["SE1", "SE2", "SE3", "SE4"]),
                    vol.Optional(
                        CONF_CURRENCY,
                        default=current.get(
                            CONF_CURRENCY, DEFAULT_CURRENCY
                        ),
                    ): vol.In(["SEK", "EUR", "NOK", "DKK"]),
                }
            ),
        )

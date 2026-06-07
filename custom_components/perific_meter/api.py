"""Client for the undocumented Perific/Enegic app API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any

from aiohttp import ClientError, ClientSession, FormData

from .const import API_BASE_URL, APP_ORIGIN

_LOGGER = logging.getLogger(__name__)


class PerificApiError(Exception):
    """Base exception for Perific API errors."""


class PerificAuthError(PerificApiError):
    """Raised when Perific authentication fails."""


@dataclass(slots=True)
class PerificItem:
    """A Perific account item."""

    item_id: int
    item_type: str
    item_sub_type: str
    item_state: str
    name: str | None
    timezone: str | None


class PerificApiClient:
    """Small read-only client for the Perific/Enegic app API."""

    def __init__(
        self,
        session: ClientSession,
        username: str,
        password: str,
        *,
        base_url: str = API_BASE_URL,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._base_url = base_url.rstrip("/")
        self._token: str | None = None

    @property
    def token(self) -> str | None:
        """Return the current API token."""

        return self._token

    async def async_authenticate(self) -> str:
        """Create a fresh Perific/Enegic token."""

        payload = {"username": self._username, "password": self._password}
        _LOGGER.debug(
            "Perific auth: attempting login for user '%s' to %s/createtoken",
            self._username,
            self._base_url,
        )
        try:
            data = await self._async_request("PUT", "/createtoken", json=payload, auth=False)
        except PerificAuthError:
            raise
        except PerificApiError as err:
            _LOGGER.error("Authentication request failed: %s", err)
            raise PerificAuthError(str(err)) from err

        _LOGGER.debug("Perific auth: response type=%s", type(data).__name__)
        token = _extract_token(data)
        if not token:
            _LOGGER.error("Could not extract token from auth response: %s", data)
            raise PerificAuthError("Authentication response did not include a token")

        _LOGGER.debug("Perific auth: success, got token")
        self._token = token
        return token

    async def async_refresh_token(self) -> str:
        """Refresh the current token, falling back to full authentication."""

        if not self._token:
            return await self.async_authenticate()

        payload = {
            "Username": self._username,
            "Password": self._password,
            "Token": self._token,
        }
        data = await self._async_request("PUT", "/refreshtoken", json=payload)
        token = _extract_token(data)
        if not token:
            _LOGGER.debug("Refresh response did not include a token, creating a new one")
            return await self.async_authenticate()

        self._token = token
        return token

    async def async_get_user_info(self) -> dict[str, Any]:
        """Return user information for validation."""

        return await self._async_request("GET", "/getuserinfo")

    async def async_get_account_overview(self) -> dict[str, Any]:
        """Return account overview, including latest phase packet."""

        return await self._async_request("GET", "/getaccountoverview")

    async def async_get_spot_prices(
        self,
        date_from: str,
        date_to: str,
        *,
        area: str = "SE3",
        currency: str = "SEK",
        quarterly: bool = False,
    ) -> list[dict[str, Any]]:
        """Return spot prices for the given date range and price area."""

        payload = {
            "dateFrom": date_from,
            "dateTo": date_to,
            "area": area,
            "currency": currency,
            "quarterly": quarterly,
        }
        data = await self._async_request("PUT", "/getspotprices", json=payload)
        if not isinstance(data, list):
            return []
        return data

    async def async_get_phase_data(
        self,
        item_id: int,
        start_time: datetime,
        end_time: datetime,
        *,
        resolution: str = "Realtime",
        timezone: str = "Europe/Stockholm",
    ) -> list[dict[str, Any]]:
        """Return historical phase data for a phase/current sensor item."""

        form = FormData()
        form.add_field("ItemId", str(item_id))
        form.add_field("StartTime", start_time.isoformat())
        form.add_field("EndTime", end_time.isoformat())
        form.add_field("Resolution", resolution)
        form.add_field("GroupBy", "")
        form.add_field("TimeZone", timezone)

        data = await self._async_request("PUT", "/getphasedata", data=form)
        if not isinstance(data, list):
            raise PerificApiError("Unexpected phase data response")
        return data

    async def _async_request(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        retry_auth: bool = True,
        **kwargs: Any,
    ) -> Any:
        """Send a request to the Perific/Enegic API."""

        headers = {
            "Accept": "application/json",
            "Origin": APP_ORIGIN,
            "Referer": f"{APP_ORIGIN}/",
        }
        if auth:
            if not self._token:
                await self.async_authenticate()
            headers["X-Authorization"] = self._token or ""

        url = f"{self._base_url}{path}"
        try:
            response = await self._session.request(
                method, url, headers=headers, **kwargs
            )
        except ClientError as err:
            _LOGGER.warning("Perific request error %s %s: %s", method, path, err)
            raise PerificApiError(f"Unable to connect to Perific API: {err}") from err

        if response.status >= 400:
            body = await response.text()
            _LOGGER.warning(
                "Perific API error %s %s: HTTP %d — %s",
                method, path, response.status, body[:500],
            )
            if response.status in (401, 403):
                if auth and retry_auth:
                    self._token = None
                    await self.async_authenticate()
                    return await self._async_request(
                        method, path, auth=auth, retry_auth=False, **kwargs
                    )
                raise PerificAuthError(
                    f"Perific authentication failed (HTTP {response.status})"
                ) from None
            raise PerificApiError(
                f"Perific API returned HTTP {response.status}: {body[:200]}"
            )

        try:
            return await response.json(content_type=None)
        except ValueError:
            return await response.text()


def find_phase_item(overview: dict[str, Any]) -> PerificItem | None:
    """Find the first active phase/current sensor item in an overview response."""

    for item in overview.get("Items", []):
        if (
            item.get("ItemType") == "Phase"
            and item.get("ItemSubType") == "CurrentSensor"
            and item.get("ItemState") == "Active"
        ):
            return _item_from_dict(item)
    return None


def extract_latest_phase_packet(
    overview: dict[str, Any], item_id: int
) -> dict[str, Any] | None:
    """Extract the latest phase packet for an item."""

    for item in overview.get("Items", []):
        if item.get("ItemId") == item_id:
            packet = item.get("LatestPacketFromItem")
            return packet if isinstance(packet, dict) else None
    return None


def extract_phase_energy_kwh(
    phase_data: list[dict[str, Any]],
    nominal_voltage: float,
) -> list[float] | None:
    """Extract cumulative per-phase energy (kWh) from the /getphasedata response.

    The ``q`` values in the response are cumulative milliamp-seconds (mAs)
    measured by the hardware.  We take the ``qmax`` of the last hourly entry
    which represents the running total since device installation.

    Conversion: kWh = mAs / 1000 (→As) / 3600 (→Ah) × voltage (→Wh) / 1000 (→kWh)
    """

    if not phase_data:
        return None

    # The response is a list with one entry per item; take the first
    entries = phase_data[0].get("data") if phase_data else None
    if not entries or not isinstance(entries, list):
        return None

    # Use the last hourly entry (most recent complete hour)
    last_entry = entries[-1]
    q_values = (last_entry.get("data") or {}).get("qmax", [])
    if len(q_values) < 3:
        return None

    try:
        factor = nominal_voltage / 1000.0 / 3600.0 / 1000.0  # mAs → kWh
        return [float(q_values[i]) * factor for i in range(3)]
    except (ValueError, TypeError):
        return None


def _item_from_dict(item: dict[str, Any]) -> PerificItem:
    return PerificItem(
        item_id=int(item["ItemId"]),
        item_type=item.get("ItemType", ""),
        item_sub_type=item.get("ItemSubType", ""),
        item_state=item.get("ItemState", ""),
        name=item.get("Name") or item.get("SystemName"),
        timezone=item.get("TimeZone"),
    )


def _extract_token(data: Any) -> str | None:
    if isinstance(data, str):
        return data.strip('"') or None
    if not isinstance(data, dict):
        return None
    # Check top-level keys
    for key in ("Token", "token", "AccessToken", "access_token"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    # Check nested TokenInfo
    token_info = data.get("TokenInfo") or data.get("tokenInfo")
    if isinstance(token_info, dict):
        for key in ("Token", "token"):
            value = token_info.get(key)
            if isinstance(value, str) and value:
                return value
    return None

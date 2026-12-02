"""TFA.me library for Home Assistant: client.py."""


import asyncio
import json
import logging
import time
from typing import Any

import aiohttp

from tfa_me_ha_local.const import DEVICE_MAPPING, TIMEOUT_FOR_5_MIN, TIMEOUT_MAPPING

from .exceptions import (
    TFAmeConnectionError,
    TFAmeException,
    TFAmeHTTPError,
    TFAmeJSONError,
    TFAmeTimeoutError,
)

# Debugging
_LOGGER = logging.getLogger(__name__)


class TFAmeClient:
    """Simple client to fetch sensor data from a TFA.me station/gateway."""

    def __init__(
        self,
        host: str,
        path: str = "sensors",
        timeout: int = 5,
        session: aiohttp.ClientSession | None = None,
        log_level: int = 0,
        close_session: bool = False
    ):
        """Initialize the TFA.me client.

        Args:
            host: IP address or hostname of the station.
            path: Endpoint path (default: "sensors").
            timeout: Timeout time to establish a connection
            session: Optional aiohttp.ClientSession. If not provided, a new one will be created and closed automatically.
            log_level: Log level for debug output.
            close_session: Close session after fetching data
        """
        self._host = host
        self._path = path
        self._timeout = timeout
        self._session = session
        self._data: dict = {}
        self._log_level = log_level
        self._close_session = close_session

    async def async_get_sensors(self) -> dict:
        """Fetch sensor data from the gateway.

        Raises:
            TFAmeTimeoutError: Request timed out.
            TFAmeConnectionError: Network or DNS issue.
            TFAmeHTTPError: Non-200 HTTP status code.
            TFAmeJSONError: Response was not valid JSON.
            TFAmeException: Any other unexpected error.

        Returns:
            JSON data as a dictionary.
        """
        url = f"http://{self._host}/{self._path}"

        if self._log_level >= 1:
            _LOGGER.info("Request URL '%s'", url)

        session: aiohttp.ClientSession | None = self._session

        try:
            # Reuse provided session or create a new one.
            if session is None:
                session = aiohttp.ClientSession()
                self._session = session

            async with asyncio.timeout(self._timeout):
                async with session.get(url) as resp:
                    if resp.status != 200:
                        raise TFAmeHTTPError(f"HTTP error: {resp.status}")

                    try:
                        data = await resp.json()
                    except (aiohttp.ContentTypeError, ValueError) as err:
                        raise TFAmeJSONError(
                            f"Invalid JSON response: {err}"
                        ) from err

                    if not isinstance(data, dict):
                        raise TFAmeJSONError(
                            "JSON response must be a dictionary"
                        )

                    if self._log_level >= 2:
                        _LOGGER.debug(
                            "TFAmeClient received data:\n%s",
                            json.dumps(data, indent=2),
                        )

                    self._data = data
                    return data

        except asyncio.TimeoutError as err:
            raise TFAmeTimeoutError(
                "Request to TFA.me station timed out"
            ) from err

        except aiohttp.ClientError as err:
            raise TFAmeConnectionError(
                f"Connection error: {err}"
            ) from err

        except TFAmeException:
            # Re-raise any already wrapped TFAmeException.
            raise

        except Exception as err:
            raise TFAmeException(
                f"Unexpected error: {err}"
            ) from err

        finally:
            if self._close_session and session is not None:
                if self._log_level >= 1:
                    _LOGGER.debug("Close session")

                await session.close()


    async def close(self) -> None:
        """Close open client session."""
        if self._session:
            await self._session.close()

    async def __aenter__(self) -> Any:
        """Async enter, retrun the TFAmeClient object."""
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        """Async exit.
        Args:
        ----
            _exc_info: Exec type.
        """
        if self._log_level >= 1:
            _LOGGER.debug("Close session")

        await self.close()


    def parse_and_filter_json(
        self, json_data: dict[str, Any], valid_keys: list[str],
    ) -> tuple[list[dict[str, Any]], str, str, int]:
        """Parse and filter TFA.me station/gateway JSON data.

        Args:
            json_data: JSON data from station/gateway.
            valid_keys: List of valid measurement keys.

        Raises:
            TFAmeJSONError: Invalid JSON data.

        Returns:
            filtered_sensors: Filtered list of sensors and measurements.
            gateway_id: Gateway/station ID.
            gateway_sw: Gateway/station software version.
            ts_now: Current station UTC timestamp in seconds.
                Falls back to the local system time if not provided.
        """
        filtered_sensors: list[dict[str, Any]] = []

        try:
            gateway_id = json_data["gateway_id"]

            if not isinstance(gateway_id, str):
                raise TypeError("gateway_id must be a string")

            if len(gateway_id) != 9:
                raise ValueError(
                    "gateway_id must contain exactly 9 characters"
                )

            try:
                int(gateway_id, 16)
            except ValueError as err:
                raise ValueError(
                    "gateway_id must be hexadecimal"
                ) from err

            if int(gateway_id[:2], 16) >= 0xA0:
                raise ValueError(
                    "first two characters of gateway_id must be below A0"
                )

            gateway_id = gateway_id.lower()

            sensors = json_data["sensors"]
            if not isinstance(sensors, list):
                raise TypeError("sensors must be a list")

            gateway_sw = str(json_data.get("gateway_sw", "?"))
            ts_now = int(json_data.get("ts_now", time.time()))

            for sensor in sensors:
                sensor_id = sensor["sensor_id"]
                measurements = sensor.get("measurements", {})
                filtered_measurements: dict[str, Any] = {}

                for m_name, values in measurements.items():
                    if m_name not in valid_keys:
                        continue

                    filtered_measurements[m_name] = {
                        "value": values["value"],
                        "unit": values["unit"],
                    }

                # Wind direction: calculate degrees only if not
                # provided by the station.
                if (
                    "wind_direction_deg" in valid_keys
                    and "wind_direction_deg" not in measurements
                    and "wind_direction" in measurements
                ):
                    filtered_measurements["wind_direction_deg"] = {
                        "value": round(
                            float(
                                measurements["wind_direction"]["value"]
                            ) * 22.5,
                            1,
                        ),
                        "unit": "°",
                    }

                # Rain: provide additional rain measurements.
                if "rain" in measurements:
                    for rain_key in (
                        "rain_rel",
                        "rain_1_hour",
                        "rain_24_hours",
                    ):
                        if rain_key in valid_keys:
                            filtered_measurements[rain_key] = {
                                "value": measurements["rain"]["value"],
                                "unit": measurements["rain"]["unit"],
                                "reset_rain": False,
                            }

                if filtered_measurements:
                    filtered_sensors.append({
                        "sensor_id": sensor_id,
                        "ts": sensor["ts"],
                        "measurements": filtered_measurements,
                    })

        except Exception as err:
            raise TFAmeJSONError(
                f"Invalid JSON response: {err}"
            ) from err

        return filtered_sensors, gateway_id, gateway_sw, ts_now


    def parse_and_filter_json_legacy(
        self, json_data: dict[str, Any], valid_keys: list[str],
    ) -> tuple[dict[str, dict[str, Any]], str, str, int]:
        """Parse a TFA.me station/gateway JSON dictionary to get TFAmeCoordinatorData values for coordinator.

        Args:
            json_data: JSON data from station/gateway
            valid_keys: list with valid measurement keys

        Raises:
            TFAmeJSONError: JSON data from station/gateway was not valid.
 
        Returns:
            filtered_list: Filtered entity list
            gateway_id: Gateway/station ID
            gateway_sw: Gateway/station SW number
            ts_now: Current station UTC timestamp in seconds. Falls back to the local system time if not provided by the station.
        """

        filtered_list: dict[
            str, dict[str, Any]
        ] = {}  # fitered list/dict with unique IDs & measurement data, units, etc.

        try:
            # Get gateway ID, SW version & sensor list
            gateway_id = json_data["gateway_id"]
            if not isinstance(gateway_id, str):
                raise TypeError("gateway_id must be a string")
            if len(gateway_id) != 9:
                raise ValueError("gateway_id must contain exactly 9 characters")
            try:
                int(gateway_id, 16)
            except ValueError as err:
                raise ValueError("gateway_id must be hexadecimal") from err

            if int(gateway_id[:2], 16) >= 0xA0:
                raise ValueError(
                "first two characters of gateway_id must be below A0"
            )

            gateway_id = gateway_id.lower()
            sensors = json_data["sensors"]
            if not isinstance(sensors, list):
                raise TypeError("sensors must be a list")

            gateway_sw = str(json_data.get("gateway_sw", "?"))
            ts_now = int(json_data.get("ts_now", time.time()))


            for sensor in sensors:
                sensor_id = sensor["sensor_id"]
                measurements = sensor.get("measurements", {})

                for m_name, values in measurements.items():
                    # if measurement_in_list(s = m_name, m_list = valid_keys):
                    if m_name in valid_keys:
                        # Unique ID build of "unique station/gateway ID" & "unique sensor ID"  & measurement name
                        # (IDs set while production process)
                        unique_id = f"{gateway_id}_{sensor_id}_{m_name}"

                        # Minimum base data for all entities: value, unit, ts (timestamp)
                        base = {
                            "value": values["value"],  # Measurement value
                            "unit": values["unit"], # Measurement unit
                            "ts": sensor["ts"],  # UTC reception time stamp in seconds
                        }
                        filtered_list[unique_id] = base

                        # Special cases
                        # Wind direction: calculate degrees only if not provided by the station.
                        if (m_name == "wind_direction" and "wind_direction_deg" in valid_keys  and "wind_direction_deg" not in measurements):
                            deg_id = f"{unique_id}_deg"
                            filtered_list[deg_id] = {
                                **base,
                                "unit": "°",
                                "value": round(float(values["value"]) * 22.5, 1),
                            }

                        # Rain: create extra entity relative, 1 hour, 24 hours
                        if m_name == "rain":
                            if "rain_rel" in valid_keys:
                                # relative
                                filtered_list[f"{unique_id}_rel"] = {
                                    **base,
                                    "reset_rain": False,
                                }

                            if "rain_1_hour" in valid_keys:
                                # 1 hour rain
                                filtered_list[f"{unique_id}_1_hour"] = {
                                    **base,
                                    "reset_rain": False,
                                }
                            
                            if "rain_24_hours" in valid_keys:
                                # 24 hours rain
                                filtered_list[f"{unique_id}_24_hours"] = {
                                    **base,
                                    "reset_rain": False,
                                }

        except Exception as err:
            raise TFAmeJSONError(f"Invalid JSON response: {err}") from err
        else:
            return filtered_list, gateway_id, gateway_sw, ts_now


    def get_device_description(self, serial: str) -> str:
        """Return the device description for a TFA.me serial number."""
        type_id = serial[:2].upper()
        return DEVICE_MAPPING.get(type_id, "?")

    def get_device_timeout(self, sensor_id: str) -> int:
        """Return the timeout time for a station or sensor."""

        try:
            timeout_val = TIMEOUT_MAPPING[sensor_id[:2].upper()]
        except KeyError:
            timeout_val = TIMEOUT_FOR_5_MIN
        return timeout_val

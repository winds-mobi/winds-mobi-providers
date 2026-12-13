"""ParaWeather provider for winds-mobi-providers.

Set PARAWEATHER_API_KEY and provide station coordinates via API latitude/longitude
or PARAWEATHER_COORDINATES JSON mapping station IDs to latitude/longitude.
"""

import json
import math
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from winds_mobi_provider import Q_, Pressure, Provider, ProviderException, StationNames, StationStatus, ureg


class ParaWeather(Provider):
    provider_code = "paraweather"
    provider_name = "ParaWeather"
    provider_url = "https://www.xpander.ro"
    api_url = "https://www.xpander.ro/api/"

    def fetch_stations(self):
        key = os.environ.get("PARAWEATHER_API_KEY")
        if not key:
            raise ProviderException("Missing PARAWEATHER_API_KEY")
        response = None
        try:
            response = requests.get(
                self.api_url,
                headers={"Authorization": f"Bearer {key}"},
                timeout=(self.connect_timeout, self.read_timeout),
                allow_redirects=False,
            )
            if 300 <= response.status_code < 400:
                raise requests.RequestException("Unexpected redirect")
            response.raise_for_status()
            return response.json()["meteo"]
        except (requests.RequestException, KeyError, TypeError, ValueError):
            pass
        finally:
            # Do not retain credentials or authenticated response objects in traceback locals.
            del key, response
        # Raise outside the handler so the original request exception is not retained.
        raise ProviderException("Unable to retrieve ParaWeather data") from None

    def process_data(self):
        coordinates_file = Path(__file__).resolve().parent.parent / "paraweather-coordinates.json"

        if os.environ.get("PARAWEATHER_COORDINATES"):
            coordinates = json.loads(os.environ["PARAWEATHER_COORDINATES"])
        else:
            with coordinates_file.open(encoding="utf-8") as f:
                coordinates = json.load(f)

        stations = self.fetch_stations()
        if not isinstance(stations, dict):
            raise ProviderException("Invalid meteo object")

        for station_id, station in stations.items():
            try:
                self.process_station(str(station_id), station, coordinates)
            except Exception:
                self.log.exception("ParaWeather station %s failed", station_id)

    def process_station(self, station_id, station, coordinates):
        name = str(station.get("location") or f"ParaWeather {station_id}")
        if name.lower().startswith(("reserved", "rezerved")):
            return

        fallback = coordinates.get(station_id, {})
        lat = station.get("latitude", fallback.get("latitude"))
        lon = station.get("longitude", fallback.get("longitude"))
        if lat is None or lon is None:
            self.log.warning("Station %s skipped: missing coordinates", station_id)
            return

        valid = station.get("status", "").lower() == "online"

        values = None
        timestamp = None
        if valid:
            reason = "missing data object"
            try:
                raw = station["data"]
                limits = {
                    "ta": (-60, 60),
                    "rh": (0, 100),
                    "pa": (300, 1100),
                    "ws": (0, 100),
                    "wdn": (0, 360),
                    "wg": (0, 120),
                }
                values = {}
                reason = "invalid data object"
                if not isinstance(raw, dict):
                    raise ValueError
                for field, (lower, upper) in limits.items():
                    reason = f"missing or malformed {field}"
                    if isinstance(raw.get(field), bool):
                        raise ValueError
                    value = float(raw[field])
                    reason = f"non-finite or out-of-range {field}"
                    if not math.isfinite(value) or not lower <= value <= upper:
                        raise ValueError
                    values[field] = value
                reason = "invalid timestamp"
                timestamp = int(
                    datetime.strptime(station["ts"], "%Y-%m-%d %H:%M:%S")
                    .replace(tzinfo=ZoneInfo("Europe/Bucharest"))
                    .timestamp()
                )
                # Treat all-zero sensor payload as suspect; keep station RED until checked.
                reason = "suspect all-zero sensor payload"
                if all(values[k] == 0 for k in ("ws", "wg", "wdn", "ta", "rh")):
                    raise ValueError
            except (KeyError, ValueError, TypeError, OverflowError):
                valid = False
                self.log.warning("Station %s: rejected measurement (%s)", station_id, reason)

        altitude = station.get("elevation")
        if altitude is not None:
            altitude = float(altitude)
        saved = self.save_station(
            provider_id=station_id,
            names=StationNames(short_name=name, name=name),
            latitude=float(lat),
            longitude=float(lon),
            status=StationStatus.GREEN if valid else StationStatus.RED,
            altitude=altitude,
            timezone=None,  # Let winds.mobi resolve the station location timezone.
            url={"default": self.provider_url},
        )
        if not valid or self.has_measure(saved, timestamp):
            return
        measure = self.create_measure(
            station=saved,
            _id=timestamp,
            wind_direction=values["wdn"] % 360,
            wind_average=Q_(values["ws"], ureg.meter / ureg.second),
            wind_maximum=Q_(values["wg"], ureg.meter / ureg.second),
            temperature=Q_(values["ta"], ureg.degC),
            humidity=values["rh"],
            pressure=Pressure(Q_(values["pa"], ureg.hPa), qnh=None, qff=None),
        )
        self.insert_measures(saved, [measure])


def paraweather():
    ParaWeather().process_data()


if __name__ == "__main__":
    paraweather()

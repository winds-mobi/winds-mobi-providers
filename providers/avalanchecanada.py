"""Avalanche Canada weather stations.

Data source: the Avalanche Canada public weather API, https://weather.prod.avalanche.ca (docs at
https://avalanche.ca/api-docs). No API key is needed.

Avalanche Canada aggregates stations from several agencies (BC Ministry of Transportation & Infrastructure, Parks
Canada, Kananaskis Country, Alberta, Yukon, Avalanche Québec and its own stations); each station's `source` field
names the original owner.

- `/stations` lists all stations, with name, location, elevation and timezone.
- `/stations/{id}/measurements?fromDate=...&toDate=...` returns the hourly measurements of one station (the last 7
  days when no dates are given). Wind speeds are in km/h.

Terms: waiting for Avalanche Canada's written agreement, see https://github.com/winds-mobi/winds-mobi-providers/issues/180
"""

from zoneinfo import ZoneInfo

import arrow
import requests

from winds_mobi_provider import Q_, Pressure, Provider, ProviderException, StationNames, StationStatus, ureg

API_URL = "https://weather.prod.avalanche.ca"

# Measurements are hourly: fetching the last few hours is enough to fill short gaps
RECENT_HOURS = 6


def recent_dates(now: arrow.Arrow) -> dict:
    """`fromDate`/`toDate` covering the last RECENT_HOURS hours.

    The API ignores `fromDate` without `toDate`, and `toDate` is exclusive. Both are rounded to the hour so the
    requests can be served from Avalanche Canada's CDN cache.
    """
    hour = now.to("UTC").floor("hour")
    return {
        "fromDate": hour.shift(hours=-RECENT_HOURS).format("YYYY-MM-DDTHH:mm:ss[Z]"),
        "toDate": hour.shift(hours=1).format("YYYY-MM-DDTHH:mm:ss[Z]"),
    }


def wind_speed(value):
    return None if value is None else Q_(value, ureg.kilometer / ureg.hour)


def has_wind(row: dict) -> bool:
    return row.get("windSpeedAvg") is not None or row.get("windSpeedGust") is not None


def measure_key(row: dict) -> int:
    return arrow.get(row["measurementDateTime"]).int_timestamp


def measure_values(row: dict) -> dict:
    """Arguments for `Provider.create_measure()` from one API row."""
    wind_average = wind_speed(row.get("windSpeedAvg"))
    # Some stations (e.g. Alberta Government) have no gust sensor: use the average as the maximum
    wind_maximum = wind_speed(row.get("windSpeedGust")) or wind_average
    pressure = row.get("stationPressure")
    return {
        "wind_direction": row.get("windDirAvg"),
        "wind_average": wind_average,
        "wind_maximum": wind_maximum,
        "temperature": None if row.get("airTempAvg") is None else Q_(row["airTempAvg"], ureg.degC),
        "humidity": row.get("relativeHumidity"),
        "pressure": None if pressure is None else Pressure(qfe=Q_(pressure, ureg.hPa), qnh=None, qff=None),
    }


class AvalancheCanada(Provider):
    provider_code = "avalanchecanada"
    provider_name = "avalanche.ca"
    provider_url = "https://avalanche.ca"

    provider_urls = {
        "default": "https://avalanche.ca/weather/stations/{id}",
        "en": "https://avalanche.ca/weather/stations/{id}",
        "fr": "https://avalanche.ca/fr/weather/stations/{id}",
    }

    def get_json(self, session, path, **params):
        result = session.get(f"{API_URL}{path}", params=params, timeout=(self.connect_timeout, self.read_timeout))
        result.raise_for_status()
        return result.json()

    def process_data(self):
        try:
            self.log.info("Processing Avalanche Canada data...")

            session = requests.Session()
            dates = recent_dates(arrow.utcnow())

            for ac_station in self.get_json(session, "/stations"):
                station_id = None
                try:
                    ac_id = str(ac_station["stationId"])
                    station_id = self.get_station_id(ac_id)

                    rows = [
                        row
                        for row in self.get_json(session, f"/stations/{ac_id}/measurements", **dates)
                        if row.get("measurementDateTime") and has_wind(row)
                    ]
                    if not rows:
                        # Stations without a wind sensor, or with no recent wind data
                        continue

                    station = self.save_station(
                        ac_id,
                        StationNames(short_name=ac_station["name"], name=ac_station["name"]),
                        ac_station["latitude"],
                        ac_station["longitude"],
                        StationStatus.GREEN,
                        altitude=ac_station.get("elevation"),
                        timezone=ZoneInfo(ac_station["timezone"]) if ac_station.get("timezone") else None,
                        url={lang: url.format(id=ac_id) for lang, url in self.provider_urls.items()},
                    )
                    station_id = station["_id"]

                    measures = []
                    for row in sorted(rows, key=measure_key):
                        key = measure_key(row)
                        if self.has_measure(station, key):
                            continue
                        try:
                            measures.append(self.create_measure(station, key, **measure_values(row)))
                        except ProviderException as e:
                            self.log.warning(f"Error while processing measure '{key}' for station '{station_id}': {e}")
                        except Exception as e:
                            self.log.exception(
                                f"Error while processing measure '{key}' for station '{station_id}': {e}"
                            )

                    # Oldest first, so the station's last measure is the newest
                    self.insert_measures(station, measures)

                except ProviderException as e:
                    self.log.warning(f"Error while processing station '{station_id}': {e}")
                except Exception as e:
                    self.log.exception(f"Error while processing station '{station_id}': {e}")

        except Exception as e:
            self.log.exception(f"Error while processing Avalanche Canada: {e}")

        self.log.info("...Done!")


def avalanchecanada():
    AvalancheCanada().process_data()


if __name__ == "__main__":
    avalanchecanada()

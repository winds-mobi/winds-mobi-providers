from datetime import UTC, datetime, timedelta

import arrow
import requests

from winds_mobi_provider import Q_, Pressure, Provider, ProviderException, StationNames, StationStatus, ureg

# Environment and Climate Change Canada (ECCC) surface observations (SWOB) from the GeoMet OGC API: ECCC's own
# stations, NAV CANADA's, and the partner networks the API carries (provincial forestry, Parks Canada, ...). Partner
# networks that are only on the Datamart (one request per station and observation) are deliberately left out.
#
# Licence: ECCC Data Servers End-use Licence (https://eccc-msc.github.io/open-data/licence/readme_en/). Free to use
# and redistribute, partner data included, provided the originator is attributed: the station name ends with the
# originator's code, e.g. "(BC-FOR)".
#
# Each run (every 10 minutes) makes ~5 requests:
# - the ~370 minutely stations, at each 10-minute mark of the last 30 minutes: their record carries a rolling
#   10-minute average, so one small query per mark gives a real 10-minute value;
# - every other record of the last 2 hours: mostly hourly stations, published up to ~1 hour late.
#
# Duplicates: one winds.mobi station per physical station. Airports send an AUTO and a MAN report under two MSC ids,
# so stations are keyed by their ICAO code when they have one. Stations the METAR provider already has are skipped.
# Other co-located stations are left to the nightly `find_duplicates` admin job.
OGC_URL = "https://api.weather.gc.ca/collections/swob-realtime/items"
PAST_CONDITIONS_URL = "https://weather.gc.ca/past_conditions/index_{lang}.html?station={tc_id}"
# Partner stations have no page at ECCC, and the data has no link to the originating agency's station page
SOURCE_URL = "https://api.weather.gc.ca/collections/swob-realtime"
OGC_PAGE_SIZE = 10000
LOOKBACK = timedelta(hours=2)
MINUTELY_LOOKBACK = timedelta(minutes=30)
MINUTELY_MARK = timedelta(minutes=10)

# Wind averaging windows, preferred first: winds.mobi shows 10-minute averages
WIND_WINDOWS = ("pst10mts", "pst2mts", "pst1mt", "pst1hr")
# Anemometer at 10 m, unspecified height, or at the precipitation gauge (~2 m)
WIND_HEIGHTS = ("10m_", "", "pcpn_gag_")
FALLBACK_GUSTS = (
    "max_wnd_spd_10m_pst1hr",
    "max_wnd_spd_pst1hr",
    "max_pk_wnd_spd_10m_pst1hr",
    "max_wnd_spd_pcpn_gag_2m_pst1hr",
)
# Some networks (e.g. NL-DFFA) send no average direction, only the direction of the strongest gust
FALLBACK_DIRECTIONS = (
    "wnd_dir_10m_pst10mts_max_spd",
    "wnd_dir_10m_pst1hr_max_spd",
    "wnd_dir_pst1hr_max_spd",
    "wnd_dir_max_spd_2m_pst1hr",
)

METADATA = ("msc_id", "stn_nam", "date_tm", "data_pvdr", "icao_stn_id", "tc_id")
MEASURES = (
    "air_temp",
    "rel_hum",
    "stn_pres",
    "mslp",
    *(f"max_wnd_gst_spd_10m_{window}" for window in WIND_WINDOWS),
    *FALLBACK_GUSTS,
    *FALLBACK_DIRECTIONS,
    *(
        f"{kind}_{height}{window}"
        for kind in ("avg_wnd_spd", "avg_wnd_dir", "max_wnd_spd")
        for height in WIND_HEIGHTS
        for window in WIND_WINDOWS
    ),
)


def to_number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def find_wind(observation: dict) -> tuple[int, float, float, float] | None:
    """(window rank, average km/h, direction °, maximum km/h) from the preferred averaging window, or None."""
    for rank, window in enumerate(WIND_WINDOWS):
        for height in WIND_HEIGHTS:
            average = to_number(observation.get(f"avg_wnd_spd_{height}{window}"))
            if average is None:
                continue
            directions = (f"avg_wnd_dir_{height}{window}", *FALLBACK_DIRECTIONS)
            direction = next((v for v in (to_number(observation.get(k)) for k in directions) if v is not None), None)
            if direction is None:
                continue
            gusts = (f"max_wnd_spd_{height}{window}", f"max_wnd_gst_spd_10m_{window}", *FALLBACK_GUSTS)
            maximum = next((v for v in (to_number(observation.get(k)) for k in gusts) if v is not None), None)
            return rank, average, direction, max(average, maximum) if maximum is not None else average
    return None


def get_wind(observation: dict) -> tuple[float, float, float] | None:
    """(average km/h, direction °, maximum km/h), or None."""
    wind = find_wind(observation)
    return wind[1:] if wind else None


def wind_rank(observation: dict) -> int:
    """Lower is better: the index of the averaging window the wind comes from."""
    wind = find_wind(observation)
    return wind[0] if wind else len(WIND_WINDOWS)


def get_icao(observation: dict) -> str | None:
    if icao := observation.get("icao_stn_id"):
        return icao
    # Transport Canada ids are ICAO codes without the leading "C" (e.g. "ZHY" for CZHY)
    if tc_id := observation.get("tc_id"):
        return f"C{tc_id}"
    return None


def station_key(observation: dict) -> str:
    """winds.mobi station id of an observation: airports send an AUTO and a MAN report under two MSC ids."""
    return get_icao(observation) or observation["msc_id"]


def clean_name(name: str) -> str:
    name = " ".join(name.split())
    return name.title() if name.isupper() else name


def parse_feature(feature: dict) -> dict:
    observation = {key.removesuffix("-value"): value for key, value in feature["properties"].items()}
    longitude, latitude, *elevation = feature["geometry"]["coordinates"]
    observation.update(lat=latitude, long=longitude, stn_elev=elevation[0] if elevation else None)
    return observation


class Eccc(Provider):
    provider_code = "eccc"
    provider_name = "weather.gc.ca"
    provider_url = "https://eccc-msc.github.io/open-data/licence/readme_en/"

    def get(self, url, **kwargs) -> requests.Response:
        response = requests.get(url, timeout=(self.connect_timeout, self.read_timeout), **kwargs)
        response.raise_for_status()
        return response

    def get_properties(self) -> str:
        # Only ask for the properties we use (the full records are 10x bigger). The API refuses unknown ones.
        queryables = self.get(f"{OGC_URL.removesuffix('/items')}/queryables", params={"f": "json"}).json()
        wanted = [f"{key}-value" for key in METADATA] + list(MEASURES)
        return ",".join(p for p in wanted if p in queryables["properties"])

    def fetch(self, properties: str, period: str, minutely: bool) -> list[dict]:
        """Records of a period ("start/end") or at an instant."""
        observations = []
        offset = 0
        while True:
            data = self.get(
                OGC_URL,
                params={
                    "f": "json",
                    "datetime": period,
                    "_is-minutely_obs-value": "true" if minutely else "false",
                    "properties": properties,
                    "limit": OGC_PAGE_SIZE,
                    "offset": offset,
                },
            ).json()
            features = data.get("features", [])
            observations.extend(parse_feature(feature) for feature in features)
            offset += len(features)
            if not features or offset >= data.get("numberMatched", 0):
                return observations

    def fetch_all(self, now: datetime) -> list[dict]:
        properties = self.get_properties()
        observations = self.fetch(properties, f"{now - LOOKBACK:%Y-%m-%dT%H:%M:%SZ}/{now:%Y-%m-%dT%H:%M:%SZ}", False)
        step = MINUTELY_MARK.total_seconds()
        mark = datetime.fromtimestamp(now.timestamp() // step * step, UTC)
        while mark > now - MINUTELY_LOOKBACK:
            try:
                observations += self.fetch(properties, f"{mark:%Y-%m-%dT%H:%M:%SZ}", True)
            except requests.RequestException as e:
                self.log.warning(f"Unable to fetch the minutely stations at {mark:%H:%M}: {e}")
            mark -= MINUTELY_MARK
        return observations

    def get_station_url(self, observation: dict) -> str | dict:
        """ECCC's past 24 hours page for stations with a Transport Canada id (ECCC's own, NAV CANADA), else the
        data source."""
        icao = get_icao(observation)
        if not icao or not icao.startswith("C") or len(icao) != 4:
            return SOURCE_URL
        tc_id = icao[1:].lower()
        return {
            "default": PAST_CONDITIONS_URL.format(lang="e", tc_id=tc_id),
            "en": PAST_CONDITIONS_URL.format(lang="e", tc_id=tc_id),
            "fr": PAST_CONDITIONS_URL.format(lang="f", tc_id=tc_id),
        }

    def save(self, key: str, observations: list[dict], metar_ids: set[str]):
        if f"metar-{key}" in metar_ids:
            # Already on winds.mobi through the METAR provider
            return
        # For each time, the observation with the best wind: an airport's AUTO report (10-minute average) rather
        # than its MAN report (2-minute average)
        best: dict[str, dict] = {}
        for observation in observations:
            time = observation["date_tm"]
            if time not in best or wind_rank(observation) < wind_rank(best[time]):
                best[time] = observation
        observations = sorted((o for o in best.values() if get_wind(o)), key=lambda o: o["date_tm"])
        if not observations:
            return
        latest = observations[-1]

        short_name = clean_name(latest["stn_nam"])
        data_provider = latest.get("data_pvdr") or "ECCC"
        station = self.save_station(
            provider_id=key,
            names=lambda names: StationNames(short_name, f"{short_name} ({data_provider})"),
            latitude=latest["lat"],
            longitude=latest["long"],
            status=StationStatus.GREEN,
            altitude=to_number(latest.get("stn_elev")),
            url=self.get_station_url(latest),
        )

        measures = []
        for observation in observations:
            measure_key = arrow.get(observation["date_tm"]).int_timestamp
            if self.has_measure(station, measure_key):
                continue
            average, direction, maximum = get_wind(observation)
            temperature = to_number(observation.get("air_temp"))
            station_pressure = to_number(observation.get("stn_pres"))
            sea_level_pressure = to_number(observation.get("mslp"))
            try:
                measures.append(
                    self.create_measure(
                        station,
                        measure_key,
                        direction,
                        Q_(average, ureg.kilometer / ureg.hour),
                        Q_(maximum, ureg.kilometer / ureg.hour),
                        temperature=Q_(temperature, ureg.degC) if temperature is not None else None,
                        humidity=to_number(observation.get("rel_hum")),
                        pressure=Pressure(
                            qfe=Q_(station_pressure, ureg.hPa) if station_pressure is not None else None,
                            qnh=None,
                            qff=Q_(sea_level_pressure, ureg.hPa) if sea_level_pressure is not None else None,
                        ),
                    )
                )
            except ProviderException as e:
                self.log.warning(f"Error while processing measure '{measure_key}' for station '{station['_id']}': {e}")
        self.insert_measures(station, measures)

    def process_data(self):
        self.log.info("Processing ECCC data...")
        try:
            metar_ids = {s["_id"] for s in self.mongo_db.stations.find({"pv-code": "metar"}, {"_id": 1})}
            observations = self.fetch_all(datetime.now(UTC))

            by_station: dict[str, list[dict]] = {}
            for observation in observations:
                if observation.get("msc_id") and observation.get("date_tm") and observation.get("stn_nam"):
                    by_station.setdefault(station_key(observation), []).append(observation)
            self.log.info(f"{len(observations)} observations from {len(by_station)} stations")

            for key, station_observations in by_station.items():
                try:
                    self.save(key, station_observations, metar_ids)
                except ProviderException as e:
                    self.log.warning(f"Error while processing station '{key}': {e}")
                except Exception as e:
                    self.log.exception(f"Error while processing station '{key}': {e}")

        except Exception as e:
            self.log.exception(f"Error while processing ECCC: {e}")

        self.log.info("...Done!")


def eccc():
    Eccc().process_data()


if __name__ == "__main__":
    eccc()

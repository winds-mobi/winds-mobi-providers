import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import arrow
import requests
from lxml import etree

from winds_mobi_provider import Q_, Pressure, Provider, ProviderException, StationNames, StationStatus, ureg

# Environment and Climate Change Canada (ECCC) surface observations (SWOB): ECCC's own stations, NAV CANADA's, and
# ~35 partner networks (provincial transport, forestry and agriculture ministries, Parks Canada, ...).
#
# Licence: ECCC Data Servers End-use Licence (https://eccc-msc.github.io/open-data/licence/readme_en/). Free to use
# and redistribute, partner data included, provided the originator is attributed: each observation carries its
# attribution notice in `data_attrib_not`, and the station name ends with the originator's code, e.g. "(BC-TRAN)".
#
# Two sources, same SWOB element names:
# - the GeoMet OGC API (`swob-realtime`): one paged query returns every station it carries;
# - the Datamart (one directory per station, one XML file per observation) for the partner networks the OGC API
#   doesn't carry. Checked 2026-12-11: BC-TRAN, AB-MAI, BC-MAF, MB-*, NB-*, ... are missing from the OGC API.
#
# Scheduling: one job every 10 minutes. Each run reads what changes fast, and every ~30 minutes also the rest:
# - every run: the ~370 minutely stations at each 10-minute mark (their record carries a rolling 10-minute average,
#   one small query per mark), the OGC API's last minutes, and the road-weather networks (2-6 minutes, newest file);
# - every ~30 minutes: the OGC API's last hours (hourly stations, published up to ~1 hour late) and the hourly
#   Datamart networks (published up to ~5 hours late).
#
# Duplicates: one winds.mobi station per physical station. Airports send an AUTO and a MAN report under two MSC ids,
# so stations are keyed by their ICAO code when they have one. Stations the METAR provider already has are skipped.
# Other co-located stations are left to the nightly `find_duplicates` admin job.
OGC_URL = "https://api.weather.gc.ca/collections/swob-realtime/items"
DATAMART_URL = "https://dd.weather.gc.ca/today/observations/swob-ml/partners"
PAST_CONDITIONS_URL = "https://weather.gc.ca/past_conditions/index_{lang}.html?station={tc_id}"
# Road weather, an observation every 2-6 minutes: read every run, newest file only (winds.mobi shows ~10 minutes)
FAST_DATAMART_NETWORKS = ("nb-rwin", "ns-rwin", "pe-rwin")
HOURLY_DATAMART_NETWORKS = (
    "ab_agriculture",
    "bc-RioTinto",
    "bc-agriculture",
    "bc-crd",
    "bc-env-aq",
    "bc-mvrd",
    "bc-tran",
    "dnd-ccg-lighthouse",
    "mb-firewx",
    "mb_agriculture",
    "nb-firewx",
    "nt-forestry",
    "on-trca",
    "on_water",
)
FAST_LOOKBACK = timedelta(minutes=30)
# Hourly data is published up to ~1 hour late (OGC API), up to ~5 hours for some Datamart networks (mb_agriculture,
# nb-firewx). Datamart files already stored are not downloaded again.
HOURLY_LOOKBACK = timedelta(hours=3)
HOURLY_DATAMART_LOOKBACK = timedelta(hours=6)
HOURLY_EVERY = timedelta(minutes=25)  # with the 10-minute schedule: every third run
MINUTELY_MARK = timedelta(minutes=10)
OGC_PAGE_SIZE = 10000

# Wind averaging windows, preferred first: winds.mobi shows 10-minute averages
WIND_WINDOWS = ("pst10mts", "pst2mts", "pst1mt", "pst1hr")
# Anemometer at 10 m, unspecified height, or at the precipitation gauge (~2 m, AB-MAI)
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

METADATA = (
    "msc_id",
    "stn_nam",
    "date_tm",
    "data_pvdr",
    "data_attrib_not",
    "icao_stn_id",
    "tc_id",
)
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
    """SWOB values are numbers in the OGC API, strings in the XML, and "MSNG" when missing."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def get_wind(observation: dict) -> tuple[float, float, float] | None:
    """(average km/h, direction °, maximum km/h) from the preferred averaging window available, or None."""
    wind = find_wind(observation)
    return wind[1:] if wind else None


def wind_rank(observation: dict) -> int:
    """Lower is better: the index of the averaging window the wind comes from."""
    wind = find_wind(observation)
    return wind[0] if wind else len(WIND_WINDOWS)


def find_wind(observation: dict) -> tuple[int, float, float, float] | None:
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


def parse_ogc_feature(feature: dict) -> dict:
    observation = {key.removesuffix("-value"): value for key, value in feature["properties"].items()}
    longitude, latitude, *elevation = feature["geometry"]["coordinates"]
    observation.update(lat=latitude, long=longitude, stn_elev=elevation[0] if elevation else None)
    return observation


def parse_swob_xml(content: bytes) -> dict:
    observation = {}
    for element in etree.fromstring(content).iter("{*}element"):
        observation.setdefault(element.get("name"), element.get("value"))
    return observation


# "2026-12-11-1900-bc-tran-11092-AUTO-swob.xml", "2026-12-11-1900-...-AUTO-CCA-swob.xml" (correction),
# "20261211T2030Z_DND-CCG_SWOB_1060901.xml" (lighthouses)
DATAMART_FILE = re.compile(r"(\d{4})-?(\d\d)-?(\d\d)[-T](\d\d)(\d\d)")


def datamart_file_time(file_name: str) -> datetime | None:
    match = DATAMART_FILE.match(file_name)
    if not match:
        return None
    return datetime(*map(int, match.groups()), tzinfo=UTC)


class Eccc(Provider):
    provider_code = "eccc"
    provider_name = "weather.gc.ca"
    provider_url = "https://eccc-msc.github.io/open-data/licence/readme_en/"

    def get(self, url, **kwargs) -> requests.Response:
        response = requests.get(url, timeout=(self.connect_timeout, self.read_timeout), **kwargs)
        response.raise_for_status()
        return response

    def ogc_properties(self) -> str:
        # Only ask for the properties we use (the full records are 10x bigger). The API refuses unknown ones.
        if not hasattr(self, "_ogc_properties"):
            queryables = self.get(f"{OGC_URL.removesuffix('/items')}/queryables", params={"f": "json"}).json()
            wanted = [f"{key}-value" for key in METADATA] + list(MEASURES)
            self._ogc_properties = ",".join(p for p in wanted if p in queryables["properties"])
        return self._ogc_properties

    def fetch_ogc(self, start: datetime, end: datetime | None = None, minutely: bool = False) -> list[dict]:
        """Records between start and end, or at the instant `start` if no end."""
        period = f"{start:%Y-%m-%dT%H:%M:%SZ}" + (f"/{end:%Y-%m-%dT%H:%M:%SZ}" if end else "")
        observations = []
        offset = 0
        while True:
            data = self.get(
                OGC_URL,
                params={
                    "f": "json",
                    "datetime": period,
                    "_is-minutely_obs-value": "true" if minutely else "false",
                    "properties": self.ogc_properties(),
                    "limit": OGC_PAGE_SIZE,
                    "offset": offset,
                },
            ).json()
            features = data.get("features", [])
            observations.extend(parse_ogc_feature(feature) for feature in features)
            offset += len(features)
            if not features or offset >= data.get("numberMatched", 0):
                return observations

    def list_links(self, url: str, pattern: str) -> list[str]:
        return re.findall(pattern, self.get(url).text)

    def fetch_datamart_station(self, station_url: str, start: datetime, max_files: int | None = None) -> list[dict]:
        """Observations since `start`, newest first. Older files are only downloaded if not stored yet."""
        files = [
            (time, "-CC" in name, name)
            for name in self.list_links(station_url, r'href="([^"/?]+\.xml)"')
            if (time := datamart_file_time(name))
        ]
        observations = []
        seen_times = set()
        # Newest first, and for the same time the latest correction ("-CCA-", "-CCB-") before the original
        for time, _, file_name in sorted(files, reverse=True):
            if time < start:
                break
            if time in seen_times:
                continue
            seen_times.add(time)
            if max_files is not None and len(observations) >= max_files:
                break
            if observations and self.has_measure(
                {"_id": self.get_station_id(station_key(observations[0]))}, int(time.timestamp())
            ):
                break
            observations.append(parse_swob_xml(self.get(station_url + file_name).content))
        return observations

    def fetch_datamart(
        self, networks: tuple[str, ...], start: datetime, end: datetime, max_files: int | None = None
    ) -> list[dict]:
        days = sorted({f"{start:%Y%m%d}", f"{end:%Y%m%d}"})
        station_urls = []
        for network in networks:
            for day in days:
                url = f"{DATAMART_URL}/{network}/{day}/"
                try:
                    station_urls.extend(url + name for name in self.list_links(url, r'href="([^"?/][^"]*/)"'))
                except requests.RequestException as e:
                    self.log.warning(f"Unable to list Datamart network '{network}' for {day}: {e}")

        def fetch(url):
            try:
                return self.fetch_datamart_station(url, start, max_files)
            except Exception as e:
                self.log.warning(f"Unable to fetch Datamart station '{url}': {e}")
                return []

        with ThreadPoolExecutor(max_workers=8) as executor:
            return [observation for result in executor.map(fetch, station_urls) for observation in result]

    def get_station_url(self, observation: dict) -> str | dict:
        """ECCC's past 24 hours page for stations with a Transport Canada id (ECCC's own, NAV CANADA), else the
        licence: the data has no link to the originating agency's own station page."""
        icao = get_icao(observation)
        if not icao or not icao.startswith("C") or len(icao) != 4:
            return self.provider_url
        tc_id = icao[1:]
        return {
            "default": PAST_CONDITIONS_URL.format(lang="e", tc_id=tc_id.lower()),
            "en": PAST_CONDITIONS_URL.format(lang="e", tc_id=tc_id.lower()),
            "fr": PAST_CONDITIONS_URL.format(lang="f", tc_id=tc_id.lower()),
        }

    def save(self, key: str, observations: list[dict], metar_ids: set[str]):
        # For each time, the observation with the best wind: an airport's AUTO report (10-minute average) rather
        # than its MAN report (2-minute average), a minutely record rather than none
        best: dict[str, dict] = {}
        for observation in observations:
            time = observation["date_tm"]
            if time not in best or wind_rank(observation) < wind_rank(best[time]):
                best[time] = observation
        observations = [o for o in best.values() if get_wind(o)]
        if not observations:
            return
        if f"metar-{key}" in metar_ids:
            # Already on winds.mobi through the METAR provider
            return
        latest = max(observations, key=lambda o: o["date_tm"])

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
        for observation in sorted(observations, key=lambda o: o["date_tm"]):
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

    def fetch(self, now: datetime, hourly: bool) -> list[dict]:
        observations = []

        def collect(name, fetch):
            try:
                observations.extend(fetch())
            except Exception as e:
                self.log.exception(f"Error while fetching {name}: {e}")

        # Minutely stations, at each 10-minute mark of the lookback
        mark = datetime.fromtimestamp(
            now.timestamp() // MINUTELY_MARK.total_seconds() * MINUTELY_MARK.total_seconds(), UTC
        )
        while mark > now - FAST_LOOKBACK:
            collect(f"the OGC API at {mark:%H:%M}", lambda mark=mark: self.fetch_ogc(mark, minutely=True))
            mark -= MINUTELY_MARK
        lookback = HOURLY_LOOKBACK if hourly else FAST_LOOKBACK
        collect("the OGC API", lambda: self.fetch_ogc(now - lookback, now))
        collect(
            "the fast Datamart networks",
            lambda: self.fetch_datamart(FAST_DATAMART_NETWORKS, now - FAST_LOOKBACK, now, max_files=1),
        )
        if hourly:
            collect(
                "the hourly Datamart networks",
                lambda: self.fetch_datamart(HOURLY_DATAMART_NETWORKS, now - HOURLY_DATAMART_LOOKBACK, now),
            )
        return observations

    def process_data(self):
        self.log.info("Processing ECCC data...")
        try:
            now = datetime.now(UTC)
            # The slow part (hourly stations) at most every HOURLY_EVERY, whatever the schedule
            hourly = bool(self.redis.set("eccc/hourly", 1, nx=True, ex=int(HOURLY_EVERY.total_seconds())))
            metar_ids = {s["_id"] for s in self.mongo_db.stations.find({"pv-code": "metar"}, {"_id": 1})}

            observations = self.fetch(now, hourly)
            by_station: dict[str, list[dict]] = {}
            for observation in observations:
                if observation.get("msc_id") and observation.get("date_tm") and observation.get("stn_nam"):
                    by_station.setdefault(station_key(observation), []).append(observation)
            self.log.info(
                f"{'Hourly' if hourly else 'Fast'} run: "
                f"{len(observations)} observations from {len(by_station)} stations"
            )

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

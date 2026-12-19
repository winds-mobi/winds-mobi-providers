import re
from zoneinfo import ZoneInfo

import arrow
import requests
from lxml import etree

from winds_mobi_provider import Provider, ProviderException, StationNames, StationStatus

timezone = ZoneInfo("Europe/Zurich")
dd_pattern = re.compile(r"(\d*)°.([\d.]*)'.([ONWS]+)")


def dms2dd(degrees, minutes, seconds, direction):
    dd = float(degrees) + float(minutes) / 60 + float(seconds) / (60 * 60)
    if direction == "W" or direction == "S":
        dd *= -1
    return dd


def parse_dms(dms):
    parts = dd_pattern.match(dms).groups()
    lat = dms2dd(parts[0], parts[1], 0, parts[2])
    return lat


def fetch_xml(url, connect_timeout, read_timeout):
    try:
        response = requests.get(url, timeout=(connect_timeout, read_timeout))
        response.raise_for_status()
    except requests.RequestException as e:
        # Single-station hosts (meteo-oberwallis.ch, lorawista.ch) are often briefly down or return 403
        raise ProviderException(f"Unable to fetch '{url}': {e}") from e
    if not response.content.strip():
        raise ProviderException(f"Empty response from '{url}' (HTTP {response.status_code})")
    try:
        return etree.fromstring(response.content)
    except etree.XMLSyntaxError as e:
        raise ProviderException(f"Invalid XML from '{url}': {e} (content: {response.content[:200]!r})") from e


class FgaType1StationParser:
    url_pattern = "https://meteo-oberwallis.ch/wetter/{}/daten.xml"

    def __init__(self, path):
        self.url = self.url_pattern.format(path)
        self._station = None

    def parse(self, connect_timeout, read_timeout):
        self._station = fetch_xml(self.url, connect_timeout, read_timeout).find("./station")

    def name(self):
        return self._get_value("./station/station")

    def longitude(self):
        deg = self._get_value("./station/station_longitude")
        return parse_dms(deg)

    def latitude(self):
        deg = self._get_value("./station/station_latitude")
        return parse_dms(deg)

    def elevation(self):
        return self._get_value("./elevation/elevation")

    def key(self):
        time = self._get_value("./time/date_time")
        return arrow.get(time, "D.MM.YYYY H:mm:ss").replace(tzinfo=timezone).int_timestamp

    def direction(self):
        direction = self._get_value("./wind/direction_grad") or self._get_value("./wind/direction_wind")
        if direction is None:
            return None
        return direction.replace("°", "")

    def speed(self):
        return self._get_value("./wind/speed")

    def speed_max(self):
        return self._get_value("./gust/gust")

    def rain(self):
        return self._get_value("./precipitation/rain")

    def temperature(self):
        return self._get_value("./temperature/temperature")

    def humidity(self):
        return self._get_value("./humidity/humidity")

    def _get_value(self, path):
        element = self._station.find(path)
        if element is None:
            return None
        return element.attrib.get("value")


class FgaType2StationParser:
    url_pattern = "https://meteo-oberwallis.ch/wetter/{}/daten.xml"

    def __init__(self, path, name, lon, lat):
        self.url = self.url_pattern.format(path)
        self.station_name = name
        self.lon = lon
        self.lat = lat
        self._station = None

    def parse(self, connect_timeout, read_timeout):
        self._station = fetch_xml(self.url, connect_timeout, read_timeout).find("./station")

    def name(self):
        return self.station_name

    def longitude(self):
        return self.lon

    def latitude(self):
        return self.lat

    def elevation(self):
        return self._get_value("./elevation/elevation")

    def key(self):
        time = self._get_value("./time/date_time")
        return arrow.get(time, "D.MM.YYYY H:mm:ss").replace(tzinfo=timezone).int_timestamp

    def direction(self):
        return self._get_value("./wind/direction_wind")

    def speed(self):
        return self._get_value("./wind/speed")

    def speed_max(self):
        return self._get_value("./gust/gust_1h_max")

    def rain(self):
        return self._get_value("./precipitation/rain")

    def temperature(self):
        return self._get_value("./temperature/temperature")

    def humidity(self):
        return self._get_value("./humidity/humidity")

    def _get_value(self, path):
        element = self._station.find(path)
        if element is None:
            return None
        return element.attrib.get("value")


class LorawistaParser:
    url_pattern = "https://www.lorawista.ch/api/{}.xml"  # This URL is protected by an IPs whitelisting

    def __init__(self, path):
        self.url = self.url_pattern.format(path)
        self._station = None

    def parse(self, connect_timeout, read_timeout):
        self._station = fetch_xml(self.url, connect_timeout, read_timeout)

    def name(self):
        return self._station.findtext("stationname")

    def longitude(self):
        return self._station.findtext("stationlongitude")

    def latitude(self):
        return self._station.findtext("stationlatitude")

    def elevation(self):
        return self._station.findtext("elevation")

    def key(self):
        time = self._station.findtext("timestamp")
        return arrow.get(time, "YYYY-MM-DTH:mm:ss.SZ").int_timestamp

    def direction(self):
        return self._station.findtext("winddir")

    def speed(self):
        return self._station.findtext("windspeed")

    def speed_max(self):
        return self._station.findtext("windmax")

    def rain(self):
        return None

    def temperature(self):
        return self._station.findtext("celcius")

    def humidity(self):
        return self._station.findtext("humid")

    def pressure(self):
        return self._station.findtext("baro")


class FluggruppeAletsch(Provider):
    provider_code = "aletsch"
    provider_name = "fluggruppe-aletsch.ch"
    provider_url = "https://fluggruppe-aletsch.ch"

    stations = [
        ("ried-brig", FgaType1StationParser("ried-brig/XML")),
        ("bellwald", FgaType1StationParser("fleschen/XML")),
        ("fieschertal", FgaType1StationParser("fieschertal/XML")),
        ("chaeserstatt", FgaType1StationParser("chaeserstatt/XML")),
        ("jeizinen", FgaType1StationParser("jeizinen/XML")),
        ("grimsel", FgaType1StationParser("grimselpass/XML")),
        ("hohbiel", FgaType1StationParser("hohbiel/XML")),
        ("rothorli", FgaType1StationParser("rothorli/XML")),
        ("klaena", FgaType2StationParser("klaena", "Rosswald Klaena", "8.0632", "46.3135")),
        ("bitsch", LorawistaParser("bitsch")),
        ("susten", LorawistaParser("susten")),
        ("ritzingerfeld", LorawistaParser("ritzingerfeld")),
    ]

    def process_data(self):
        self.log.info("Processing Fluggruppe Aletsch data...")
        for station_id, parser in self.stations:
            try:
                parser.parse(self.connect_timeout, self.read_timeout)

                station = self.save_station(
                    station_id,
                    StationNames(short_name=parser.name(), name=parser.name()),
                    parser.latitude(),
                    parser.longitude(),
                    StationStatus.GREEN,
                    altitude=parser.elevation(),
                )

                key = parser.key()
                if not self.has_measure(station, key):
                    try:
                        measure = self.create_measure(
                            station,
                            key,
                            parser.direction(),
                            parser.speed(),
                            parser.speed_max(),
                            rain=parser.rain(),
                            temperature=parser.temperature(),
                            humidity=parser.humidity(),
                        )

                        self.insert_measures(station, measure)
                    except ProviderException as e:
                        self.log.warning(f"Error while processing measure '{key}' for station '{station_id}': {e}")
                    except Exception as e:
                        self.log.exception(f"Error while processing measure '{key}' for station '{station_id}': {e}")

            except ProviderException as e:
                self.log.warning(f"Error while processing station '{station_id}': {e}")
            except Exception as e:
                self.log.exception(f"Error while processing station '{station_id}': {e}")

        self.log.info("Done !")


def aletsch():
    aletsch_provider = FluggruppeAletsch()
    aletsch_provider.process_data()


if __name__ == "__main__":
    aletsch()

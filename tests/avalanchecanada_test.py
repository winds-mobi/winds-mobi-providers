from unittest import mock

import arrow
import pytest

from providers import avalanchecanada
from providers.avalanchecanada import AvalancheCanada, has_wind, measure_values, recent_dates

# Cut from real responses of https://weather.prod.avalanche.ca on 2026-12-07
STATIONS = [
    {
        "stationId": 1,
        "name": "Burstall Pass",
        "latitude": 50.758183,
        "longitude": -115.36667,
        "elevation": 2300,
        "timezone": "America/Edmonton",
        "externalId": "C4000254",
        "source": "Kananaskis Country",
    },
    {
        "stationId": 2,
        "name": "Ernest-Laforce",
        "latitude": 48.9,
        "longitude": -66.0,
        "elevation": 600,
        "timezone": "America/Toronto",
        "externalId": "CQK2",
        "source": "Avalanche Quebec",
    },
]


def row(station_id, date, wind_average, wind_direction, wind_gust=None, temperature=-8.2, humidity=81.5):
    values = {
        "stationId": station_id,
        "measurementDateTime": date,
        "airTempAvg": temperature,
        "relativeHumidity": humidity,
        "windSpeedAvg": wind_average,
        "windDirAvg": wind_direction,
        "windDirCompass": "SW",
        "stationPressure": 773,
        "snowHeight": 95,
    }
    if wind_gust is not None:
        values["windSpeedGust"] = wind_gust
    return values


MEASURES = {
    1: [
        row(1, "2026-12-07T20:00:00Z", 12.6, 230, wind_gust=25.2),
        row(1, "2026-12-07T21:00:00Z", 18.0, 245, wind_gust=32.4),
    ],
    # A snow station without wind values: never saved
    2: [row(2, "2026-12-07T15:00:00Z", None, None)],
}


def test_has_wind():
    assert has_wind(MEASURES[1][0])
    assert not has_wind(MEASURES[2][0])


def test_measure_values_are_in_km_per_h():
    values = measure_values(MEASURES[1][1])
    assert values["wind_average"].to("m/s").magnitude == pytest.approx(5.0)
    assert values["wind_maximum"].to("m/s").magnitude == pytest.approx(9.0)
    assert values["wind_direction"] == 245
    assert values["temperature"].magnitude == -8.2
    assert values["humidity"] == 81.5
    assert values["pressure"].qfe.magnitude == 773


def test_measure_values_without_gust_use_the_average():
    values = measure_values(row(1, "2026-12-07T21:00:00Z", 18.0, 245))
    assert values["wind_maximum"] == values["wind_average"]


@pytest.fixture
def provider():
    with mock.patch("winds_mobi_provider.provider.MongoClient"), mock.patch("winds_mobi_provider.provider.redis"):
        provider = AvalancheCanada()
    provider.mongo_db.stations_fix.find_one.return_value = None
    provider.save_station = mock.Mock(
        side_effect=lambda ac_id, *args, **kwargs: {"_id": f"avalanchecanada-{ac_id}", "alt": 2300, "tz": "UTC"}
    )
    provider.insert_measures = mock.Mock()
    return provider


def run(provider, stored):
    urls = []

    def get(url, params=None, timeout=None):
        urls.append((url, params))
        response = mock.Mock()
        path = url.removeprefix(avalanchecanada.API_URL)
        if path == "/stations":
            response.json.return_value = STATIONS
        elif path.startswith("/stations/") and path.endswith("/measurements"):
            response.json.return_value = MEASURES[int(path.split("/")[2])]
        else:
            raise AssertionError(f"Unexpected url {url}")
        return response

    provider.has_measure = mock.Mock(side_effect=lambda station, key: key in stored)
    with mock.patch("providers.avalanchecanada.requests.Session") as session:
        session.return_value.get.side_effect = get
        provider.process_data()
    return urls


def test_saves_only_stations_with_wind(provider):
    run(provider, stored=set())

    provider.save_station.assert_called_once()
    args, kwargs = provider.save_station.call_args
    assert args[0] == "1"
    assert args[1].short_name == "Burstall Pass"
    assert (args[2], args[3]) == (50.758183, -115.36667)
    assert kwargs["altitude"] == 2300
    assert kwargs["timezone"].key == "America/Edmonton"
    assert kwargs["url"]["default"] == "https://avalanche.ca/weather/stations/1"
    assert kwargs["url"]["fr"] == "https://avalanche.ca/fr/weather/stations/1"


def test_inserts_new_measures_oldest_first(provider):
    run(provider, stored={arrow.get("2026-12-07T20:00:00Z").int_timestamp})

    station, measures = provider.insert_measures.call_args.args
    assert station["_id"] == "avalanchecanada-1"
    assert [m["_id"] for m in measures] == [arrow.get("2026-12-07T21:00:00Z").int_timestamp]
    measure = measures[0]
    assert measure["w-avg"] == 18.0
    assert measure["w-max"] == 32.4
    assert measure["w-dir"] == 245
    assert measure["temp"] == -8.2
    assert measure["hum"] == 81.5


def test_recent_dates_change_every_run():
    assert recent_dates(arrow.get("2026-12-08T06:14:09Z")) == {
        "fromDate": "2026-12-08T00:15:00Z",
        "toDate": "2026-12-08T06:15:00Z",
    }
    assert recent_dates(arrow.get("2026-12-08T06:15:00Z"))["toDate"] == "2026-12-08T06:20:00Z"
    assert recent_dates(arrow.get("2026-12-08T06:59:30Z"))["toDate"] == "2026-12-08T07:00:00Z"


def test_requests_only_recent_measurements(provider):
    urls = run(provider, stored=set())

    measurement_calls = [(url, params) for url, params in urls if url.endswith("/measurements")]
    assert len(measurement_calls) == 2
    assert set(measurement_calls[0][1]) == {"fromDate", "toDate"}

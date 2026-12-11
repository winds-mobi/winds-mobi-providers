from datetime import UTC, datetime
from unittest import mock

import pytest
import requests

from providers.eccc import Eccc, clean_name, get_wind, parse_feature, station_key
from winds_mobi_provider import StationStatus

FEATURE = {
    "geometry": {"type": "Point", "coordinates": [-115.780996, 60.83954, 164.005]},
    "properties": {
        "msc_id-value": "2202402",
        "stn_nam-value": "HAY RIVER CLIMATE",
        "date_tm-value": "2026-12-11T19:00:00.000Z",
        "data_pvdr-value": "MSC",
        "tc_id-value": "ZHY",
        "avg_wnd_spd_10m_pst10mts": 25.4,
        "avg_wnd_dir_10m_pst10mts": 323,
        "max_wnd_spd_10m_pst10mts": 35.7,
        "avg_wnd_spd_10m_pst2mts": 22.3,
        "avg_wnd_dir_10m_pst2mts": 326,
        "max_wnd_spd_10m_pst1hr": 40.0,
        "air_temp": -12.0,
        "rel_hum": 83,
        "stn_pres": 993.4,
    },
}
PARTNER_FEATURE = {
    "geometry": {"type": "Point", "coordinates": [-121.39666, 58.83811, 584.0]},
    "properties": {
        "msc_id-value": "BC_WMB_117",
        "stn_nam-value": "SIERRA",
        "date_tm-value": "2026-12-11T19:00:00.000Z",
        "data_pvdr-value": "BC-FOR",
        "avg_wnd_spd_10m_pst10mts": 1,
        "avg_wnd_dir_10m_pst10mts": 308,
    },
}


@pytest.fixture
def provider():
    with (
        mock.patch("winds_mobi_provider.provider.MongoClient"),
        mock.patch("winds_mobi_provider.provider.redis"),
        mock.patch("winds_mobi_provider.provider.TimezoneFinder"),
    ):
        provider = Eccc()
    provider.mongo_db.stations_fix.find_one.return_value = None
    provider.save_station = mock.Mock(
        side_effect=lambda provider_id, **kwargs: {"_id": f"eccc-{provider_id}", "alt": 0}
    )
    provider.has_measure = mock.Mock(return_value=False)
    provider.insert_measures = mock.Mock()
    return provider


def test_parse_feature():
    observation = parse_feature(FEATURE)
    assert observation["msc_id"] == "2202402"
    assert (observation["lat"], observation["long"], observation["stn_elev"]) == (60.83954, -115.780996, 164.005)


def test_wind_prefers_10_minute_average_with_its_own_gust():
    assert get_wind(parse_feature(FEATURE)) == (25.4, 323.0, 35.7)


def test_wind_falls_back_to_hourly_gust_then_average():
    observation = {"avg_wnd_spd_10m_pst2mts": 10, "avg_wnd_dir_10m_pst2mts": 90, "max_wnd_spd_10m_pst1hr": 20}
    assert get_wind(observation) == (10.0, 90.0, 20.0)
    assert get_wind({"avg_wnd_spd_pcpn_gag_pst10mts": 12, "avg_wnd_dir_pcpn_gag_pst10mts": 300}) == (12.0, 300.0, 12.0)


def test_wind_direction_falls_back_to_gust_direction():
    # NL-DFFA: no average direction, only the direction of the strongest gust of the hour
    observation = {"avg_wnd_spd_pst10mts": 8.2, "max_wnd_spd_pst1hr": 13.9, "wnd_dir_pst1hr_max_spd": 310}
    assert get_wind(observation) == (8.2, 310.0, 13.9)


def test_no_wind():
    assert get_wind({"air_temp": 1.0}) is None
    assert get_wind({"avg_wnd_spd_pst10mts": 3.0}) is None


def test_clean_name():
    assert clean_name("HAY  RIVER CLIMATE") == "Hay River Climate"
    assert clean_name("Albert Hall AGCM") == "Albert Hall AGCM"


def test_save_station_and_measure(provider):
    provider.save("CZHY", [parse_feature(FEATURE)], metar_ids=set())

    kwargs = provider.save_station.call_args.kwargs
    assert kwargs["provider_id"] == "CZHY"
    assert kwargs["status"] == StationStatus.GREEN
    assert kwargs["altitude"] == 164.005
    assert kwargs["url"]["default"] == "https://weather.gc.ca/past_conditions/index_e.html?station=zhy"
    names = kwargs["names"](mock.Mock(name=None))
    assert (names.short_name, names.name) == ("Hay River Climate", "Hay River Climate (MSC)")

    (station, measures), _ = provider.insert_measures.call_args
    assert len(measures) == 1
    assert (measures[0]["w-avg"], measures[0]["w-max"], measures[0]["w-dir"]) == (25.4, 35.7, 323)
    assert measures[0]["temp"] == -12.0


def test_partner_station(provider):
    observation = parse_feature(PARTNER_FEATURE)
    assert station_key(observation) == "BC_WMB_117"
    provider.save("BC_WMB_117", [observation], metar_ids=set())

    kwargs = provider.save_station.call_args.kwargs
    assert kwargs["url"] == "https://api.weather.gc.ca/collections/swob-realtime"  # no station page anywhere
    assert kwargs["names"](mock.Mock(name=None)).name == "Sierra (BC-FOR)"


def test_skip_station_already_on_metar(provider):
    provider.save("CZHY", [parse_feature(FEATURE)], metar_ids={"metar-CZHY"})
    provider.save_station.assert_not_called()


def test_skip_station_without_wind(provider):
    observation = {k: v for k, v in parse_feature(FEATURE).items() if "wnd" not in k}
    provider.save("CZHY", [observation], metar_ids=set())
    provider.save_station.assert_not_called()


def test_airport_auto_and_manned_reports_are_one_station(provider):
    # NAV CANADA airports send an AUTO and a MAN report under two MSC ids, with the same ICAO code
    auto = {
        "msc_id": "1100032",
        "icao_stn_id": "CYXX",
        "stn_nam": "Abbotsford",
        "date_tm": "2026-12-11T20:00:00.000Z",
        "data_pvdr": "NAV CANADA",
        "lat": 49.03,
        "long": -122.36,
        "stn_elev": 59,
        "avg_wnd_spd_10m_pst10mts": 13.0,
        "avg_wnd_dir_10m_pst10mts": 90,
        "avg_wnd_spd_10m_pst2mts": 11.2,
        "avg_wnd_dir_10m_pst2mts": 80,
    }
    manned = {**auto, "msc_id": "1100031", "avg_wnd_spd_10m_pst10mts": None, "avg_wnd_dir_10m_pst10mts": None}
    assert station_key(auto) == station_key(manned) == "CYXX"

    provider.save("CYXX", [manned, auto], metar_ids=set())

    kwargs = provider.save_station.call_args.kwargs
    assert kwargs["provider_id"] == "CYXX"
    assert kwargs["url"]["default"] == "https://weather.gc.ca/past_conditions/index_e.html?station=yxx"
    (station, measures), _ = provider.insert_measures.call_args
    # One measure for 20:00, from the AUTO report's 10-minute average
    assert [(m["w-avg"], m["w-dir"]) for m in measures] == [(13.0, 90)]


def test_fetch_all_queries(provider):
    provider.get_properties = mock.Mock(return_value="msc_id-value")
    periods = []

    def fetch(properties, period, minutely):
        periods.append((period, minutely))
        if minutely and period.endswith("19:10:00Z"):
            raise requests.ConnectTimeout("timed out")
        return [parse_feature(FEATURE)] if not minutely else []

    provider.fetch = fetch
    observations = provider.fetch_all(datetime(2026, 12, 11, 19, 25, tzinfo=UTC))

    assert periods == [
        ("2026-12-11T17:25:00Z/2026-12-11T19:25:00Z", False),
        # Minutely stations at each 10-minute mark of the last 30 minutes; a failed one doesn't stop the others
        ("2026-12-11T19:20:00Z", True),
        ("2026-12-11T19:10:00Z", True),
        ("2026-12-11T19:00:00Z", True),
    ]
    assert len(observations) == 1

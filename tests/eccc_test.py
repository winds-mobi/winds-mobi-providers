from datetime import UTC, datetime
from unittest import mock

import pytest
import requests

from providers.eccc import (
    Eccc,
    clean_name,
    datamart_file_time,
    get_wind,
    parse_ogc_feature,
    parse_swob_xml,
    station_key,
)
from winds_mobi_provider import StationStatus

SWOB_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<om:ObservationCollection xmlns="http://dms.ec.gc.ca/schema/point-observation/2.0"
    xmlns:om="http://www.opengis.net/om/1.0">
  <om:member><om:Observation><om:metadata><set><identification-elements>
    <element name="stn_nam" uom="unitless" value="EAGLE RIDGE"/>
    <element name="date_tm" uom="datetime" value="2026-12-11T19:00:00.000Z"/>
    <element name="data_pvdr" uom="unitless" value="BC-TRAN"/>
    <element name="lat" uom="&#176;" value="49.37186"/>
    <element name="long" uom="&#176;" value="-123.26969"/>
    <element name="stn_elev" uom="m" value="140"/>
    <element name="msc_id" uom="unitless" value="BC_TRAN_11191"/>
  </identification-elements></set></om:metadata>
  <om:result><elements>
    <element name="air_temp" uom="&#176;C" value="3.5"/>
    <element name="rel_hum" uom="%" value="92"/>
    <element name="stn_pres" uom="hPa" value="999"/>
    <element name="avg_wnd_spd_pst10mts" uom="km/h" value="0.9">
      <qualifier name="qa_summary" uom="unitless" value="100"/>
    </element>
    <element name="max_wnd_spd_pst1hr" uom="km/h" value="2.9"/>
    <element name="avg_wnd_dir_pst10mts" uom="&#176;" value="92"/>
    <element name="pcpn_amt_pst24hrs" uom="mm" value="MSNG"/>
  </elements></om:result></om:Observation></om:member>
</om:ObservationCollection>
"""

OGC_FEATURE = {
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


def test_parse_swob_xml():
    observation = parse_swob_xml(SWOB_XML)
    assert observation["msc_id"] == "BC_TRAN_11191"
    assert observation["avg_wnd_spd_pst10mts"] == "0.9"
    # Missing values are kept as "MSNG", and treated as missing downstream
    assert observation["pcpn_amt_pst24hrs"] == "MSNG"
    assert get_wind(observation) == (0.9, 92.0, 2.9)


def test_parse_ogc_feature():
    observation = parse_ogc_feature(OGC_FEATURE)
    assert observation["msc_id"] == "2202402"
    assert (observation["lat"], observation["long"], observation["stn_elev"]) == (60.83954, -115.780996, 164.005)


def test_wind_prefers_10_minute_average_with_its_own_gust():
    assert get_wind(parse_ogc_feature(OGC_FEATURE)) == (25.4, 323.0, 35.7)


def test_wind_falls_back_to_hourly_gust_then_average():
    assert get_wind({"avg_wnd_spd_10m_pst2mts": 10, "avg_wnd_dir_10m_pst2mts": 90, "max_wnd_spd_10m_pst1hr": 20}) == (
        10.0,
        90.0,
        20.0,
    )
    assert get_wind({"avg_wnd_spd_pcpn_gag_pst10mts": "12", "avg_wnd_dir_pcpn_gag_pst10mts": "300"}) == (
        12.0,
        300.0,
        12.0,
    )


def test_wind_direction_falls_back_to_gust_direction():
    # NL-DFFA: no average direction, only the direction of the strongest gust of the hour
    observation = {"avg_wnd_spd_pst10mts": 8.2, "max_wnd_spd_pst1hr": 13.9, "wnd_dir_pst1hr_max_spd": 310}
    assert get_wind(observation) == (8.2, 310.0, 13.9)


def test_no_wind():
    assert get_wind({"air_temp": 1.0}) is None
    assert get_wind({"avg_wnd_spd_pst10mts": "MSNG", "avg_wnd_dir_pst10mts": "92"}) is None


def test_clean_name():
    assert clean_name("HAY  RIVER CLIMATE") == "Hay River Climate"
    assert clean_name("Albert Hall AGCM") == "Albert Hall AGCM"


def test_save_station_and_measure(provider):
    provider.save("CZHY", [parse_ogc_feature(OGC_FEATURE)], metar_ids=set())

    kwargs = provider.save_station.call_args.kwargs
    assert kwargs["provider_id"] == "CZHY"
    assert kwargs["status"] == StationStatus.GREEN
    assert kwargs["altitude"] == 164.005
    assert kwargs["url"]["default"] == "https://weather.gc.ca/past_conditions/index_e.html?station=zhy"
    names = kwargs["names"](mock.Mock(name=None))
    assert (names.short_name, names.name) == ("Hay River Climate", "Hay River Climate (MSC)")

    (station, measures), _ = provider.insert_measures.call_args
    assert len(measures) == 1
    assert measures[0]["w-avg"] == 25.4
    assert measures[0]["w-max"] == 35.7
    assert measures[0]["w-dir"] == 323
    assert measures[0]["temp"] == -12.0


def test_skip_station_already_on_metar(provider):
    provider.save("CZHY", [parse_ogc_feature(OGC_FEATURE)], metar_ids={"metar-CZHY"})
    provider.save_station.assert_not_called()


def test_skip_station_without_wind(provider):
    observation = parse_ogc_feature(OGC_FEATURE)
    observation = {k: v for k, v in observation.items() if "wnd" not in k}
    provider.save("CZHY", [observation], metar_ids=set())
    provider.save_station.assert_not_called()


def test_datamart_outage_keeps_ogc_stations(provider):
    provider.fetch_ogc = mock.Mock(return_value=[parse_ogc_feature(OGC_FEATURE)])
    with mock.patch("providers.eccc.requests.get", side_effect=requests.ConnectTimeout("timed out")):
        provider.process_data()
    assert provider.save_station.call_args.kwargs["provider_id"] == "CZHY"


def test_datamart_file_time():
    assert datamart_file_time("2026-12-11-1900-bc-tran-11092-AUTO-swob.xml") == datetime(
        2026, 12, 11, 19, 0, tzinfo=UTC
    )
    assert datamart_file_time("2026-12-11-1900-bc-tran-11092-AUTO-CCA-swob.xml") == datetime(
        2026, 12, 11, 19, tzinfo=UTC
    )
    assert datamart_file_time("20261211T2030Z_DND-CCG_SWOB_1060901.xml") == datetime(2026, 12, 11, 20, 30, tzinfo=UTC)
    assert datamart_file_time("README.xml") is None


def test_datamart_prefers_correction(provider):
    listing = (
        'href="2026-12-11-1900-bc-tran-1-AUTO-swob.xml" href="2026-12-11-1900-bc-tran-1-AUTO-CCA-swob.xml" '
        'href="2026-12-11-1800-bc-tran-1-AUTO-swob.xml"'
    )
    fetched = []

    def get(url):
        fetched.append(url.rsplit("/", 1)[1])
        return mock.Mock(text=listing, content=SWOB_XML)

    provider.get = get
    provider.has_measure = mock.Mock(return_value=True)  # the 18:00 one is already stored
    provider.fetch_datamart_station("https://dd/station/", datetime(2026, 12, 11, 12, tzinfo=UTC))
    assert fetched == ["", "2026-12-11-1900-bc-tran-1-AUTO-CCA-swob.xml"]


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


def test_partner_station_key_and_url(provider):
    observation = parse_swob_xml(SWOB_XML)
    assert station_key(observation) == "BC_TRAN_11191"
    assert provider.get_station_url(observation) == provider.provider_url

from unittest import mock

import pytest
import requests

from providers.aletsch import FgaType2StationParser, LorawistaParser, fetch_xml
from winds_mobi_provider import ProviderException

URL = "https://meteo-oberwallis.ch/wetter/klaena/daten.xml"


def mock_response(content, status_code=200):
    response = mock.Mock()
    response.content = content
    response.status_code = status_code
    response.raise_for_status = mock.Mock()
    return response


@pytest.mark.parametrize("content", [b"", b"   \n"])
@mock.patch("providers.aletsch.requests.get")
def test_fetch_xml_empty_response(get, content):
    get.return_value = mock_response(content)
    with pytest.raises(ProviderException, match="Empty response from"):
        fetch_xml(URL, 7, 30)


@mock.patch("providers.aletsch.requests.get")
def test_fetch_xml_invalid_xml(get):
    get.return_value = mock_response(b"<html><body>Error")
    with pytest.raises(ProviderException, match="Invalid XML from"):
        fetch_xml(URL, 7, 30)


@mock.patch("providers.aletsch.requests.get")
def test_fetch_xml_http_error(get):
    response = mock_response(b"Forbidden", status_code=403)
    response.raise_for_status.side_effect = requests.HTTPError("403 Client Error: Forbidden")
    get.return_value = response
    with pytest.raises(ProviderException, match="Unable to fetch .*403"):
        fetch_xml(URL, 7, 30)


@mock.patch("providers.aletsch.requests.get", side_effect=requests.ConnectTimeout("Connection timed out"))
def test_fetch_xml_timeout(get):
    with pytest.raises(ProviderException, match="Unable to fetch .*timed out"):
        fetch_xml(URL, 7, 30)


@mock.patch("providers.aletsch.requests.get")
def test_fga_type2_parser_parses_station(get):
    get.return_value = mock_response(b'<root><station><wind><speed value="12.3"/></wind></station></root>')
    parser = FgaType2StationParser("klaena", "Rosswald Klaena", "8.0632", "46.3135")
    parser.parse(7, 30)
    assert parser.speed() == "12.3"


@mock.patch("providers.aletsch.requests.get")
def test_fga_type2_parser_empty_response(get):
    get.return_value = mock_response(b"")
    parser = FgaType2StationParser("klaena", "Rosswald Klaena", "8.0632", "46.3135")
    with pytest.raises(ProviderException):
        parser.parse(7, 30)


@mock.patch("providers.aletsch.requests.get")
def test_lorawista_parser_parses_station(get):
    get.return_value = mock_response(b"<data><windspeed>5</windspeed></data>")
    parser = LorawistaParser("bitsch")
    parser.parse(7, 30)
    assert parser.speed() == "5"

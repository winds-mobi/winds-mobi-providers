import json
import logging
import traceback
from copy import deepcopy
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
import requests
import sentry_sdk
from sentry_sdk.transport import Transport

from providers.paraweather import ParaWeather
from winds_mobi_provider import Q_, Pressure, ProviderException, StationStatus, ureg
from winds_mobi_provider.logging import configure_logging

SYNTHETIC_SECRET = "pw-r1-synthetic-credential"


@pytest.fixture
def provider(monkeypatch):
    # Bypass initialization to keep MongoDB, Redis and geocoding offline.
    result = ParaWeather.__new__(ParaWeather)
    result.log = logging.getLogger("paraweather")
    result.save_station = Mock(return_value={"_id": "paraweather-1", "alt": 1000})
    result.has_measure = Mock(return_value=False)
    result.mongo_db = Mock()
    result.mongo_db.stations_fix.find_one.return_value = None
    result.insert_measures = Mock()
    monkeypatch.setenv("PARAWEATHER_API_KEY", SYNTHETIC_SECRET)
    monkeypatch.setenv("PARAWEATHER_COORDINATES", "{}")
    return result


@pytest.fixture
def station():
    return {
        "location": "Test station",
        "latitude": 45,
        "longitude": 25,
        "elevation": 1000,
        "status": "online",
        "age": 0,
        "ts": "2026-01-01 12:00:00",
        "data": {"ws": 2, "wg": 4, "wdn": 360, "ta": 15, "pa": 900, "rh": 50},
    }


def response(status, payload):
    result = requests.Response()
    result.status_code = status
    result.url = "https://www.xpander.ro/api/"
    result.request = requests.Request(
        "GET", result.url, headers={"Authorization": f"Bearer {SYNTHETIC_SECRET}"}
    ).prepare()
    result._content = json.dumps(payload).encode()
    return result


def test_success(provider, station, monkeypatch):
    get = Mock(return_value=response(200, {"meteo": {"1": station}}))
    monkeypatch.setattr("providers.paraweather.requests.get", get)
    provider.process_data()
    get.assert_called_once_with(
        provider.api_url,
        headers={"Authorization": f"Bearer {SYNTHETIC_SECRET}"},
        timeout=(provider.connect_timeout, provider.read_timeout),
        allow_redirects=False,
    )
    assert provider.insert_measures.call_count == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
def test_http_error_is_sanitized(provider, monkeypatch, caplog, status):
    monkeypatch.setattr("providers.paraweather.requests.get", Mock(return_value=response(status, {})))
    assert_sanitized_failure(provider, caplog)


@pytest.mark.parametrize("failure", [requests.ConnectionError, requests.Timeout])
def test_connection_error_is_sanitized(provider, monkeypatch, caplog, failure):
    result = response(200, {})
    error = failure(f"Failed: Bearer {SYNTHETIC_SECRET}", request=result.request, response=result)
    monkeypatch.setattr("providers.paraweather.requests.get", Mock(side_effect=error))
    assert_sanitized_failure(provider, caplog)


def assert_sanitized_failure(provider, caplog):
    with pytest.raises(ProviderException) as caught:
        provider.process_data()
    error = caught.value
    assert str(error) == "Unable to retrieve ParaWeather data"
    assert error.__context__ is None
    assert error.__cause__ is None
    diagnostic = "".join(traceback.format_exception(error)) + caplog.text
    assert SYNTHETIC_SECRET not in diagnostic
    assert provider.api_url not in diagnostic
    frames = list(traceback.walk_tb(error.__traceback__))
    fetch_frame = next(frame for frame, _ in frames if frame.f_code.co_name == "fetch_stations")
    assert "key" not in fetch_frame.f_locals
    assert "response" not in fetch_frame.f_locals
    provider.insert_measures.assert_not_called()


@pytest.mark.parametrize("age", [0, 301, 3600, 3601, 86400, None, "invalid"])
def test_age_does_not_gate_storage_or_status(provider, station, age):
    station["age"] = age
    provider.process_station("1", station, {})
    expected_timestamp = int(datetime(2026, 1, 1, 12, tzinfo=ZoneInfo("Europe/Bucharest")).timestamp())
    saved = provider.save_station.return_value
    provider.has_measure.assert_called_once_with(saved, expected_timestamp)
    measure = provider.insert_measures.call_args.args[1][0]
    assert measure["_id"] == expected_timestamp
    assert int(measure["time"].timestamp()) == expected_timestamp
    assert measure["w-dir"] == 0
    assert measure["w-avg"] == 7.2
    assert provider.save_station.call_args.kwargs["status"] == StationStatus.GREEN


def test_duplicate_is_not_inserted(provider, station):
    provider.has_measure.return_value = True
    provider.process_station("1", station, {})
    provider.has_measure.assert_called_once()
    provider.insert_measures.assert_not_called()


@pytest.mark.parametrize("status", ["offline", "", "ONLINE"])
def test_station_status(provider, station, status):
    station["status"] = status
    provider.process_station("1", station, {})
    valid = status.lower() == "online"
    assert provider.save_station.call_args.kwargs["status"] == (StationStatus.GREEN if valid else StationStatus.RED)
    assert provider.insert_measures.called == valid


@pytest.mark.parametrize(
    "field,value",
    [("ws", -1), ("wg", -1), ("wdn", 361), ("pa", 0), ("rh", 101), ("ta", "NaN"), ("ws", None)],
)
def test_invalid_measurement(provider, station, field, value):
    station["data"][field] = value
    provider.process_station("1", station, {})
    assert provider.save_station.call_args.kwargs["status"] == StationStatus.RED
    provider.insert_measures.assert_not_called()


@pytest.mark.parametrize("invalid", ["timestamp", "missing_field", "all_zero"])
def test_malformed_measurement(provider, station, invalid):
    if invalid == "timestamp":
        station["ts"] = "invalid"
    elif invalid == "missing_field":
        del station["data"]["ws"]
    else:
        for field in ("ws", "wg", "wdn", "ta", "rh"):
            station["data"][field] = 0
    provider.process_station("1", station, {})
    assert provider.save_station.call_args.kwargs["status"] == StationStatus.RED
    provider.insert_measures.assert_not_called()


def test_station_pressure_is_qfe_in_hpa(provider, station):
    provider.process_station("1", station, {})
    measure = provider.insert_measures.call_args.args[1][0]
    assert measure["pres"]["qfe"] == 900
    assert measure["pres"]["qnh"] == pytest.approx(1014.2, abs=0.2)
    assert measure["pres"]["qff"] == pytest.approx(1011.3889, abs=0.1)


@pytest.mark.parametrize("quantity", [Q_(900, ureg.hPa), Q_(90000, ureg.Pa)])
def test_base_pressure_unit_conversion(provider, quantity):
    # Equivalent explicit pressure units must produce the same base calculations.
    measure = provider.create_measure(
        provider.save_station.return_value,
        1,
        0,
        1,
        2,
        temperature=Q_(15, ureg.degC),
        humidity=50,
        pressure=Pressure(quantity, None, None),
    )
    assert measure["pres"]["qfe"] == 900
    assert measure["pres"]["qnh"] == pytest.approx(1014.2, abs=0.2)
    # Manual of Barometry formula at 1000 m, 15 C (59 F), RH 50%:
    # geopotential height 999.842712 m, humidity correction 2.033606 F.
    assert measure["pres"]["qff"] == pytest.approx(1011.3889, abs=0.1)


@pytest.mark.parametrize("status", [200, 401, 503, "connection", "timeout"])
def test_sentry_diagnostics_are_sanitized(provider, monkeypatch, caplog, status):
    envelopes = []

    class MemoryTransport(Transport):
        def capture_envelope(self, envelope):
            envelopes.append(envelope)

    def get(*args, **kwargs):
        result = response(status if isinstance(status, int) else 200, {"meteo": {}})
        sentry_sdk.add_breadcrumb(type="http", data={"url": result.url, "status_code": result.status_code})
        if status in ("connection", "timeout"):
            failure = requests.Timeout if status == "timeout" else requests.ConnectionError
            raise failure("Synthetic transport failure", request=result.request, response=result)
        return result

    monkeypatch.setattr("providers.paraweather.requests.get", get)
    with sentry_sdk.isolation_scope() as scope:
        client = sentry_sdk.Client(dsn="https://public@example.invalid/1", transport=MemoryTransport)
        scope.set_client(client)
        try:
            provider.process_data()
        except ProviderException as error:
            sentry_sdk.capture_exception(error)
            provider.log.exception("Provider failed")
        if status == 200:
            sentry_sdk.capture_message("Provider completed")
        sentry_sdk.flush()
        client.close()

    assert envelopes
    serialized = b"".join(envelope.serialize() for envelope in envelopes).decode()
    assert SYNTHETIC_SECRET not in serialized + caplog.text
    assert "auth=" not in serialized
    events = [item.get_event() for envelope in envelopes for item in envelope.items if item.type == "event"]
    assert events
    if status != 200:
        frames = [
            frame
            for event in events
            for error in event.get("exception", {}).get("values", [])
            for frame in error.get("stacktrace", {}).get("frames", [])
        ]
        fetch_frames = [frame for frame in frames if frame["function"] == "fetch_stations"]
        assert fetch_frames
        assert all(
            "key" not in frame.get("vars", {}) and "response" not in frame.get("vars", {}) for frame in fetch_frames
        )


@pytest.mark.parametrize("status", [200, 401, 503, "connection", "timeout"])
def test_instrumented_http_breadcrumbs_and_spans(provider, monkeypatch, status):
    envelopes = []
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append((self.path, self.headers.get("Authorization")))
            if status == "connection":
                self.close_connection = True
                return
            if status == "timeout":
                Event().wait(0.1)
                self.close_connection = True
                return
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b'{"meteo": {}}')

        def log_message(self, *args):
            pass

    class MemoryTransport(Transport):
        def capture_envelope(self, envelope):
            envelopes.append(envelope)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(provider, "api_url", f"http://127.0.0.1:{server.server_port}/api/")
    if status == "timeout":
        monkeypatch.setattr(provider, "read_timeout", 0.02)
    try:
        with sentry_sdk.isolation_scope() as scope:
            client = sentry_sdk.Client(
                dsn="https://public@example.invalid/1", transport=MemoryTransport, traces_sample_rate=1.0
            )
            scope.set_client(client)
            with sentry_sdk.start_transaction(name="offline authentication regression"):
                try:
                    provider.fetch_stations()
                except ProviderException as error:
                    sentry_sdk.capture_exception(error)
                sentry_sdk.capture_message("Request completed")
            sentry_sdk.flush()
            client.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert received == [("/api/", f"Bearer {SYNTHETIC_SECRET}")]
    serialized = b"".join(envelope.serialize() for envelope in envelopes).decode()
    assert SYNTHETIC_SECRET not in serialized
    assert "auth=" not in serialized
    events = [item.get_event() for envelope in envelopes for item in envelope.items if item.type == "event"]
    assert any(event.get("breadcrumbs", {}).get("values") for event in events)
    transactions = [
        item.payload.json for envelope in envelopes for item in envelope.items if item.type == "transaction"
    ]
    assert any(span["op"] == "http.client" for transaction in transactions for span in transaction["spans"])


def test_sentry_configuration_restores_original_defaults(monkeypatch):
    init = Mock()
    monkeypatch.setattr("winds_mobi_provider.logging.sentry_sdk.init", init)
    monkeypatch.setattr("winds_mobi_provider.logging.dictConfig", Mock())
    configure_logging()
    assert set(init.call_args.kwargs) == {"environment"}


def test_missing_api_key(provider, monkeypatch):
    monkeypatch.delenv("PARAWEATHER_API_KEY")
    with pytest.raises(ProviderException, match="Missing PARAWEATHER_API_KEY"):
        provider.fetch_stations()


def test_invalid_meteo(provider, monkeypatch):
    monkeypatch.setattr("providers.paraweather.requests.get", Mock(return_value=response(200, {"meteo": []})))
    with pytest.raises(ProviderException, match="Invalid meteo object"):
        provider.process_data()


LIMITS = {"ta": (-60, 60), "rh": (0, 100), "pa": (300, 1100), "ws": (0, 100), "wdn": (0, 360), "wg": (0, 120)}


@pytest.mark.parametrize("field", LIMITS)
@pytest.mark.parametrize("invalid", ["missing", "text", None, True, "NaN", "Infinity", "-Infinity", "below", "above"])
def test_atomic_field_rejection(provider, station, monkeypatch, caplog, field, invalid):
    lower, upper = LIMITS[field]
    if invalid == "missing":
        del station["data"][field]
    else:
        station["data"][field] = lower - 1 if invalid == "below" else upper + 1 if invalid == "above" else invalid
    pressure = Mock(side_effect=AssertionError("Pressure must not be constructed"))
    monkeypatch.setattr("providers.paraweather.Pressure", pressure)
    create = Mock(side_effect=AssertionError("No partial measurement"))
    monkeypatch.setattr(provider, "create_measure", create)
    provider.process_station("1", station, {})
    assert provider.save_station.call_args.kwargs["status"] == StationStatus.RED
    provider.has_measure.assert_not_called()
    provider.insert_measures.assert_not_called()
    create.assert_not_called()
    pressure.assert_not_called()
    assert "Station 1: rejected measurement" in caplog.text
    assert field in caplog.text
    assert SYNTHETIC_SECRET not in caplog.text


@pytest.mark.parametrize("field", LIMITS)
@pytest.mark.parametrize("end", [0, 1])
def test_inclusive_boundaries(provider, station, field, end):
    station["data"][field] = LIMITS[field][end]
    provider.process_station("1", station, {})
    assert provider.save_station.call_args.kwargs["status"] == StationStatus.GREEN
    provider.insert_measures.assert_called_once()


@pytest.mark.parametrize("invalid", [None, "invalid", "2026-02-30 12:00:00", 123])
def test_invalid_timestamp_is_atomic(provider, station, monkeypatch, invalid):
    station["ts"] = invalid
    create = Mock()
    monkeypatch.setattr(provider, "create_measure", create)
    provider.process_station("1", station, {})
    assert provider.save_station.call_args.kwargs["status"] == StationStatus.RED
    create.assert_not_called()
    provider.insert_measures.assert_not_called()


def test_invalid_station_does_not_block_others(provider, station, monkeypatch):
    invalid = deepcopy(station)
    invalid["data"]["pa"] = 0
    monkeypatch.setattr(provider, "fetch_stations", lambda: {"bad": invalid, "good": station})
    provider.process_data()
    assert [call.kwargs["status"] for call in provider.save_station.call_args_list] == [
        StationStatus.RED,
        StationStatus.GREEN,
    ]
    provider.insert_measures.assert_called_once()


def test_previous_measurement_preserved_and_recovery(provider, station):
    saved = provider.save_station.return_value
    previous = {"_id": 1, "time": "previous", "w-avg": 7.2}
    saved["last"] = deepcopy(previous)

    def insert(stored_station, measures):
        stored_station["last"] = measures[0]

    provider.insert_measures.side_effect = insert
    station["data"]["pa"] = 0
    provider.process_station("1", station, {})
    assert saved["last"] == previous
    provider.insert_measures.assert_not_called()
    assert "last" not in provider.save_station.call_args.kwargs
    assert provider.save_station.call_args.kwargs["status"] == StationStatus.RED
    station["data"]["pa"] = 900
    provider.process_station("1", station, {})
    assert provider.save_station.call_args.kwargs["status"] == StationStatus.GREEN
    assert saved["last"]["pres"]["qfe"] == 900
    assert saved["last"]["_id"] > previous["_id"]
    provider.insert_measures.assert_called_once()


@pytest.mark.parametrize("status,payload", [(302, {}), (200, {}), (200, None), (200, "denied")])
def test_redirect_and_application_failure_are_sanitized(provider, monkeypatch, caplog, status, payload):
    result = response(status, payload)
    if status == 302:
        result.headers["Location"] = "https://example.invalid/"
    monkeypatch.setattr("providers.paraweather.requests.get", Mock(return_value=result))
    assert_sanitized_failure(provider, caplog)


@pytest.mark.parametrize("data", [None, [], "invalid", 12, {}])
def test_invalid_data_object_is_atomic(provider, station, data):
    station["data"] = data
    provider.process_station("1", station, {})
    assert provider.save_station.call_args.kwargs["status"] == StationStatus.RED
    provider.has_measure.assert_not_called()
    provider.insert_measures.assert_not_called()

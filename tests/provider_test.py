import json
from unittest import mock

from winds_mobi_provider import Provider
from winds_mobi_provider.provider import StationNames


class _DummyProvider(Provider):
    provider_code = "dummy"
    provider_name = "Dummy"
    provider_url = "https://example.com"


class _FakeRedis:
    def __init__(self, initial=None):
        self.data = dict(initial or {})

    def exists(self, key):
        return key in self.data

    def hexists(self, key, field):
        return field in self.data.get(key, {})

    def hgetall(self, key):
        return self.data.get(key, {})

    def hset(self, key, mapping=None, **kwargs):
        self.data[key] = {k: str(v) for k, v in (mapping or {}).items()}

    def expire(self, key, duration):
        pass

    def pipeline(self):
        return self

    def execute(self):
        return []


def _make_provider(station_doc, redis_data, fixes=None):
    with (
        mock.patch("winds_mobi_provider.provider.MongoClient") as mock_mongo,
        mock.patch("winds_mobi_provider.provider.redis.StrictRedis.from_url", return_value=_FakeRedis(redis_data)),
    ):
        db = mock_mongo.return_value.get_database.return_value
        db.list_collection_names.return_value = ["dummy-1"]
        db.stations.find_one.return_value = station_doc
        db.stations_fix.find_one.return_value = fixes
        provider = _DummyProvider()
    return provider, db


def _geo_cache(name="Station"):
    return {
        "json": json.dumps(
            {
                "results": [
                    {
                        "types": ["locality"],
                        "address_components": [
                            {"long_name": name, "short_name": name, "types": ["locality"]},
                            {"long_name": "Switzerland", "short_name": "CH", "types": ["country"]},
                        ],
                    }
                ]
            }
        )
    }


def test_slightly_moved_reuses_both_caches():
    prev_lat, prev_lon = 46.5, 6.5
    new_lat, new_lon = 46.50002, 6.50002  # ~2.7m
    provider, db = _make_provider(
        {"loc": {"coordinates": [prev_lon, prev_lat]}},
        {
            f"address2/{prev_lat},{prev_lon}": _geo_cache("Prev"),
            f"alt/{prev_lat},{prev_lon}": {"alt": "500", "is_peak": "False"},
        },
    )
    with mock.patch.object(provider, "_Provider__call_google_api") as mock_api:
        station = provider.save_station("1", lambda n: n, new_lat, new_lon, mock.MagicMock(value="green"))

    mock_api.assert_not_called()
    assert station["loc"]["coordinates"] == [prev_lon, prev_lat]
    assert db.stations.update_one.call_args[0][1]["$set"]["loc"]["coordinates"] == [prev_lon, prev_lat]


def test_slightly_moved_expired_alt_queries_new_coords():
    prev_lat, prev_lon = 46.5, 6.5
    new_lat, new_lon = 46.50002, 6.50002
    provider, _ = _make_provider(
        {"loc": {"coordinates": [prev_lon, prev_lat]}},
        {f"address2/{prev_lat},{prev_lon}": _geo_cache("Prev")},
    )
    with mock.patch.object(provider, "_Provider__compute_elevation", return_value=(510.0, False)) as mock_elev:
        station = provider.save_station("1", lambda n: n, new_lat, new_lon, mock.MagicMock(value="green"))

    mock_elev.assert_called_once_with(new_lat, new_lon)
    assert station["loc"]["coordinates"] == [new_lon, new_lat]


def test_slightly_moved_new_geo_cached_keeps_new_coords():
    prev_lat, prev_lon = 46.5, 6.5
    new_lat, new_lon = 46.50002, 6.50002
    provider, _ = _make_provider(
        {"loc": {"coordinates": [prev_lon, prev_lat]}},
        {
            f"address2/{new_lat},{new_lon}": _geo_cache("New"),
            f"alt/{prev_lat},{prev_lon}": {"alt": "500", "is_peak": "False"},
        },
    )
    with mock.patch.object(provider, "_Provider__compute_elevation") as mock_elev:
        station = provider.save_station("1", lambda n: n, new_lat, new_lon, mock.MagicMock(value="green"))

    mock_elev.assert_not_called()
    assert station["name"] == "New"
    assert station["loc"]["coordinates"] == [new_lon, new_lat]


def test_slightly_moved_static_names_reuses_alt_cache():
    prev_lat, prev_lon = 46.5, 6.5
    new_lat, new_lon = 46.50002, 6.50002
    provider, _ = _make_provider(
        {"loc": {"coordinates": [prev_lon, prev_lat]}},
        {f"alt/{prev_lat},{prev_lon}": {"alt": "500", "is_peak": "False"}},
    )
    with mock.patch.object(provider, "_Provider__compute_elevation") as mock_elev:
        station = provider.save_station(
            "1", StationNames("S", "Station"), new_lat, new_lon, mock.MagicMock(value="green")
        )

    mock_elev.assert_not_called()
    assert station["loc"]["coordinates"] == [prev_lon, prev_lat]


def test_slightly_moved_ignores_cached_error():
    prev_lat, prev_lon = 46.5, 6.5
    new_lat, new_lon = 46.50002, 6.50002
    provider, _ = _make_provider(
        {"loc": {"coordinates": [prev_lon, prev_lat]}},
        {
            f"address2/{prev_lat},{prev_lon}": {"error": "ProviderException('boom')"},
            f"alt/{prev_lat},{prev_lon}": {"error": "ProviderException('boom')"},
        },
    )
    with (
        mock.patch.object(
            provider,
            "_Provider__call_google_api",
            return_value=json.loads(_geo_cache("Fresh")["json"]),
        ) as mock_geo,
        mock.patch.object(provider, "_Provider__compute_elevation", return_value=(520.0, False)) as mock_elev,
    ):
        station = provider.save_station("1", lambda n: n, new_lat, new_lon, mock.MagicMock(value="green"))

    mock_geo.assert_called_once()
    mock_elev.assert_called_once_with(new_lat, new_lon)
    assert station["name"] == "Fresh"
    assert station["loc"]["coordinates"] == [new_lon, new_lat]


def test_slightly_moved_queries_mongodb_once_when_none():
    prev_lat, prev_lon = 46.5, 6.5
    new_lat, new_lon = 47.0, 7.0  # > 20m
    provider, db = _make_provider({"loc": {"coordinates": [prev_lon, prev_lat]}}, {})
    with (
        mock.patch.object(
            provider,
            "_Provider__call_google_api",
            return_value=json.loads(_geo_cache("Far")["json"]),
        ),
        mock.patch.object(provider, "_Provider__compute_elevation", return_value=(600.0, False)),
    ):
        provider.save_station("1", lambda n: n, new_lat, new_lon, mock.MagicMock(value="green"))

    assert db.stations.find_one.call_count == 1


def test_slightly_moved_with_stations_fix_coordinates():
    fixed_lat, fixed_lon = 46.6, 6.6
    provider, _ = _make_provider(
        {"loc": {"coordinates": [fixed_lon, fixed_lat]}},
        {
            f"address2/{fixed_lat},{fixed_lon}": _geo_cache("Fixed"),
            f"alt/{fixed_lat},{fixed_lon}": {"alt": "700", "is_peak": "True"},
        },
        fixes={"latitude": fixed_lat, "longitude": fixed_lon},
    )
    with mock.patch.object(provider, "_Provider__call_google_api") as mock_api:
        station = provider.save_station("1", lambda n: n, 46.5, 6.5, mock.MagicMock(value="green"))

    mock_api.assert_not_called()
    assert station["name"] == "Fixed"
    assert station["loc"]["coordinates"] == [fixed_lon, fixed_lat]


def test_haversine_antipodal_no_domain_error():
    provider, _ = _make_provider(None, {})
    distance = provider._Provider__haversine_distance(0.0, 0.0, 0.0, 180.0)
    assert distance > 20000


def test_slightly_moving_station_stops_calling_google_after_one_lookup():
    # A drifting station whose address is cached at the old position but whose elevation expired used to
    # alternate forever: each run reused one cache at the old position and called Google for the other.
    lat, lon = 46.5, 6.5
    saved = {"loc": {"coordinates": [lon, lat]}}
    provider, db = _make_provider(saved, {f"address2/{lat},{lon}": _geo_cache("Prev")})
    db.stations.find_one.side_effect = lambda *args, **kwargs: saved

    def save(*args, **kwargs):
        saved["loc"] = args[1]["$set"]["loc"]

    db.stations.update_one.side_effect = save

    geocoding = _geo_cache("New")
    calls = []

    def google_api(url, api_name):
        calls.append(api_name)
        if "elevation" in url:
            return {"results": [{"elevation": 500.0}] + [{"elevation": 500.0}] * 6}
        return json.loads(geocoding["json"])

    with mock.patch.object(provider, "_Provider__call_google_api", side_effect=google_api):
        for step in range(1, 7):
            jitter = step * 0.00002  # ~2.7m per run, always within 20m of the last saved position
            provider.save_station("1", lambda n: n, lat + jitter, lon + jitter, mock.MagicMock(value="green"))

    assert calls == ["Google Maps Elevation API"]

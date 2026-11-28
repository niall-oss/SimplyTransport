from fnmatch import fnmatch
from unittest.mock import AsyncMock, PropertyMock

from litestar import Request
from SimplyTransport.lib.cache_keys import (
    CacheKeys,
    key_builder_from_header,
    key_builder_from_path,
    key_builder_from_path_and_query,
    key_builder_from_query,
    vary_by_encoding,
)


def _request(path_params=None, query_params=None, headers=None):
    request = AsyncMock(spec=Request)
    type(request).path_params = PropertyMock(return_value=path_params or {})
    type(request).query_params = PropertyMock(return_value=query_params or {})
    type(request).headers = PropertyMock(return_value=headers or {})
    return request


def test_key_builder_from_path():
    template = CacheKeys.StopMaps.STOP_MAP_KEY_TEMPLATE
    key_builder = key_builder_from_path(template, "stop_id")
    request = _request(path_params={"stop_id": "123"})

    assert key_builder(request) == "identity:stop_map:123"


def test_key_builder_stop_detailed():
    template = CacheKeys.StopApi.DETAILED_KEY_TEMPLATE
    key_builder = key_builder_from_path(template, "id")
    request = _request(path_params={"id": "8240DB000324"})

    assert key_builder(request) == "identity:stop_detailed:8240DB000324"


def test_key_builder_from_path_with_multiple_args():
    template = CacheKeys.Schedules.SCHEDULE_KEY_TEMPLATE
    key_builder = key_builder_from_path(template, "stop_id", "day")
    request = _request(path_params={"stop_id": "123", "day": "1"})

    assert key_builder(request) == "identity:schedule:123:1"


def test_key_builder_from_path_with_missing_args():
    template = CacheKeys.Schedules.SCHEDULE_KEY_TEMPLATE
    key_builder = key_builder_from_path(template, "stop_id", "day")
    request = _request(path_params={"stop_id": "123"})

    assert key_builder(request) == "identity:schedule:123:None"


def test_key_builder_from_query():
    template = CacheKeys.StopMaps.STOP_MAP_KEY_TEMPLATE
    key_builder = key_builder_from_query(template, "stop_id")
    request = _request(query_params={"stop_id": "123"})

    assert key_builder(request) == "identity:stop_map:123"


def test_key_builder_from_query_with_multiple_args():
    template = CacheKeys.Schedules.SCHEDULE_KEY_TEMPLATE
    key_builder = key_builder_from_query(template, "stop_id", "day")
    request = _request(query_params={"stop_id": "123", "day": "1"})

    assert key_builder(request) == "identity:schedule:123:1"


def test_key_builder_from_query_with_missing_args():
    template = CacheKeys.Schedules.SCHEDULE_KEY_TEMPLATE
    key_builder = key_builder_from_query(template, "stop_id", "day")
    request = _request(query_params={"stop_id": "123"})

    assert key_builder(request) == "identity:schedule:123:None"


def test_key_builder_from_query_nearby_map():
    template = CacheKeys.StopMaps.STOP_MAP_NEARBY_KEY_TEMPLATE
    key_builder = key_builder_from_query(template, "latitude", "longitude", "radius_meters")
    request = _request(query_params={"latitude": "53.1", "longitude": "-7.2", "radius_meters": "800"})

    assert key_builder(request) == "identity:stop_map_nearby:53.1:-7.2:800"


def test_nearby_map_cache_key_builder_defaults_radius():
    from SimplyTransport.controllers.api.map_controller import _nearby_map_cache_key_builder

    request = _request(query_params={"latitude": "53.1", "longitude": "-7.2"})

    assert _nearby_map_cache_key_builder(request) == "identity:stop_map_nearby:53.1:-7.2:1200"


def test_key_builder_from_path_and_query():
    template = CacheKeys.Schedules.SCHEDULE_KEY_TEMPLATE
    key_builder = key_builder_from_path_and_query(template, path_args=["stop_id"], query_args=["day"])
    request = _request(path_params={"stop_id": "123"}, query_params={"day": "1"})

    assert key_builder(request) == "identity:schedule:123:1"


def test_key_builder_from_path_and_query_with_missing_args():
    template = CacheKeys.Schedules.SCHEDULE_KEY_TEMPLATE
    key_builder = key_builder_from_path_and_query(template, path_args=["stop_id"], query_args=["day"])
    request = _request(path_params={"stop_id": "123"}, query_params={})

    assert key_builder(request) == "identity:schedule:123:None"


def test_key_builder_from_header():
    template = CacheKeys.StopMaps.STOP_MAP_KEY_TEMPLATE
    key_builder = key_builder_from_header(template, "stop_id")
    request = _request(headers={"stop_id": "123"})

    assert key_builder(request) == "identity:stop_map:123"


def test_key_builder_from_header_with_missing_args():
    template = CacheKeys.StopMaps.STOP_MAP_KEY_TEMPLATE
    key_builder = key_builder_from_header(template, "stop_id")
    request = _request(headers={})

    assert key_builder(request) == "identity:stop_map:None"


def test_vary_by_encoding_prefixes_negotiated_encoding():
    key_builder = key_builder_from_path(CacheKeys.StopMaps.STOP_MAP_KEY_TEMPLATE, "stop_id")

    def key_for(accept_encoding: str) -> str:
        return key_builder(
            _request(path_params={"stop_id": "123"}, headers={"accept-encoding": accept_encoding})
        )

    assert key_for("gzip, deflate, br, zstd") == "zstd:stop_map:123"
    assert key_for("gzip, br") == "br:stop_map:123"
    assert key_for("gzip") == "gzip:stop_map:123"
    assert key_for("") == "identity:stop_map:123"


def test_vary_by_encoding_keys_still_match_delete_patterns():
    key = vary_by_encoding(lambda request: "realtime:stop:42")(_request(headers={"accept-encoding": "zstd"}))

    assert fnmatch(key, CacheKeys.RealTime.REALTIME_STOP_DELETE_KEY_TEMPLATE.value.format(stop_id="42"))
    assert fnmatch(key, CacheKeys.RealTime.REALTIME_STOP_DELETE_ALL_KEY_TEMPLATE.value)

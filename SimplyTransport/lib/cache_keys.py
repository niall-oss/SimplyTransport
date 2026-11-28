from collections.abc import Callable
from enum import StrEnum

from litestar import Request
from litestar.config.response_cache import default_cache_key_builder

from .compression import request_encoding


class CacheKeys:
    class Meta(StrEnum):
        ALL_KEYS = "*"

    class StopApi(StrEnum):
        DETAILED_KEY_TEMPLATE = "stop_detailed:{id}"
        DETAILED_DELETE_ALL_KEY_TEMPLATE = "*stop_detailed:*"

    class StopMaps(StrEnum):
        STOP_MAP_KEY_TEMPLATE = "stop_map:{stop_id}"
        STOP_MAP_DELETE_ALL_KEY_TEMPLATE = "*stop_map:*"
        STOP_MAP_DELETE_KEY_TEMPLATE = "*stop_map:{stop_id}"
        STOP_MAP_NEARBY_KEY_TEMPLATE = "stop_map_nearby:{latitude}:{longitude}:{radius_meters}"
        STOP_MAP_NEARBY_DELETE_ALL_KEY_TEMPLATE = "*stop_map_nearby:*"
        STOP_MAP_NEARBY_DELETE_KEY_TEMPLATE = "*stop_map_nearby:{latitude}:{longitude}:{radius_meters}"

    class RouteMaps(StrEnum):
        ROUTE_MAP_KEY_TEMPLATE = "route_map:{route_id}:{direction}"
        ROUTE_MAP_DELETE_ALL_KEY_TEMPLATE = "*route_map:*"
        ROUTE_MAP_DELETE_KEY_TEMPLATE = "*route_map:{route_id}:*"

    class Schedules(StrEnum):
        SCHEDULE_KEY_TEMPLATE = "schedule:{stop_id}:{day}"
        SCHEDULE_DELETE_ALL_KEY_TEMPLATE = "*schedule:*"
        SCHEDULE_DELETE_KEY_TEMPLATE = "*schedule:{stop_id}:*"

    class RealTime(StrEnum):
        REALTIME_STOP_KEY_TEMPLATE = "realtime:stop:{stop_id}"
        REALTIME_STOP_DELETE_ALL_KEY_TEMPLATE = "*realtime:stop:*"
        REALTIME_STOP_DELETE_KEY_TEMPLATE = "*realtime:stop:{stop_id}"
        REALTIME_STOP_TABLE_KEY_TEMPLATE = "realtime:stop:table:{stop_id}"
        REALTIME_STOP_TABLE_DELETE_ALL_KEY_TEMPLATE = "*realtime:stop:table:*"
        REALTIME_STOP_TABLE_DELETE_KEY_TEMPLATE = "*realtime:stop:table:{stop_id}"
        REALTIME_TRIP_KEY_TEMPLATE = "realtime:trip:{trip_id}"
        REALTIME_TRIP_DELETE_ALL_KEY_TEMPLATE = "*realtime:trip:*"
        REALTIME_TRIP_DELETE_KEY_TEMPLATE = "*realtime:trip:{trip_id}"
        REALTIME_ROUTE_KEY_TEMPLATE = "realtime:route:{route_id}:{direction}"
        REALTIME_ROUTE_DELETE_ALL_KEY_TEMPLATE = "*realtime:route:*"
        REALTIME_ROUTE_DELETE_KEY_TEMPLATE = "*realtime:route:{route_id}:*"

    class StaticMaps(StrEnum):
        STATIC_MAP_AGENCY_ROUTE_KEY_TEMPLATE = "static_map:agency:route:{agency_id}"
        STATIC_MAP_AGENCY_ROUTE_DELETE_ALL_KEY_TEMPLATE = "*static_map:agency:route:*"
        STATIC_MAP_AGENCY_ROUTE_DELETE_KEY_TEMPLATE = "*static_map:agency:route:{agency_id}"
        STATIC_MAP_STOP_KEY_TEMPLATE = "static_map:stop:{map_type}"
        STATIC_MAP_STOP_DELETE_ALL_KEY_TEMPLATE = "*static_map:stop:*"
        STATIC_MAP_STOP_DELETE_KEY_TEMPLATE = "*static_map:stop:{map_type}"

    class Delays(StrEnum):
        DELAYS_AGGREGATED_SPECIFIC_KEY_TEMPLATE = (
            "delays_aggregated_specific:{stop_id}:{route_code}:{scheduled_time}"
        )
        DELAYS_AGGREGATED_SPECIFIC_DELETE_ALL_KEY_TEMPLATE = "*delays_aggregated_specific:*"
        DELAYS_AGGREGATED_SPECIFIC_DELETE_KEY_TEMPLATE = (
            "*delays_aggregated_specific:{stop_id}:{route_code}:*"
        )
        DELAYS_SPECIFIC_KEY_TEMPLATE = "delays_specific:{stop_id}:{route_code}:{scheduled_time}"
        DELAYS_SPECIFIC_DELETE_ALL_KEY_TEMPLATE = "*delays_specific:*"
        DELAYS_SPECIFIC_DELETE_KEY_TEMPLATE = "*delays_specific:{stop_id}:{route_code}:*"
        DELAYS_SPECIFIC_SLIM_KEY_TEMPLATE = "delays_specific_slim:{stop_id}:{route_code}:{scheduled_time}"
        DELAYS_SPECIFIC_SLIM_DELETE_ALL_KEY_TEMPLATE = "*delays_specific_slim:*"
        DELAYS_SPECIFIC_SLIM_DELETE_KEY_TEMPLATE = "*delays_specific_slim:{stop_id}:{route_code}:*"
        DELAYS_AGGREGATED_ROUTE_KEY_TEMPLATE = "delays_aggregated_route:{route_code}"
        DELAYS_AGGREGATED_ROUTE_DELETE_ALL_KEY_TEMPLATE = "*delays_aggregated_route:*"
        DELAYS_AGGREGATED_ROUTE_DELETE_KEY_TEMPLATE = "*delays_aggregated_route:{route_code}"
        DELAYS_HTML_ROUTE_KEY_TEMPLATE = "delays_html_route:{route_code}"
        DELAYS_HTML_ROUTE_DELETE_ALL_KEY_TEMPLATE = "*delays_html_route:*"
        DELAYS_HTML_ROUTE_DELETE_KEY_TEMPLATE = "*delays_html_route:{route_code}"
        DELAYS_RECORDING_KEY_TEMPLATE = "delays_recording:{route_code}:{stop_id}:{scheduled_time}"

    class Statistics(StrEnum):
        STATIC_STATS_KEY_TEMPLATE = "stats:static:most_recent"
        OPERATOR_STATS_KEY_TEMPLATE = "stats:operators:most_recent"
        STOP_FEATURES_STATS_KEY_TEMPLATE = "stats:stop_features:most_recent"
        DELAYS_STATS_KEY_TEMPLATE = "stats:delays:most_recent"
        STATISTICS_DELETE_ALL_KEY_TEMPLATE = "*stats:*"


KeyBuilder = Callable[[Request], str]


def vary_by_encoding(key_builder: KeyBuilder) -> KeyBuilder:
    """
    Prefix a cache key with the response encoding the request negotiates.

    The response cache sits outside the compression middleware, so it stores the already-compressed
    body. Without the prefix a zstd body cached for one client would be replayed to a client that only
    accepts brotli or gzip. A prefix (not a suffix) keeps the ``*key`` delete patterns matching.
    """

    def _key_builder(request: Request) -> str:
        return f"{request_encoding(request.headers.get('accept-encoding', ''))}:{key_builder(request)}"

    return _key_builder


encoding_aware_default_key_builder = vary_by_encoding(default_cache_key_builder)


def simple_key_builder(template: StrEnum) -> KeyBuilder:
    """
    Builds a simple cache key from a template without any parameters.

    Args:
        template (StrEnum): The template for the cache key.

    Returns:
        callable: A function that takes a request object and returns the cache key.
    """

    def _key_builder(request: Request) -> str:
        return template.value

    return vary_by_encoding(_key_builder)


def key_builder_from_path(template: StrEnum, *args) -> KeyBuilder:
    """
    Builds a cache key based on the provided template and IDs.

    Args:
        template (str): The template string containing the placeholders for the IDs.
        *args: Variable number of path parameter names.

    Returns:
        callable: A function that takes a `Request` object and returns the cache key.
    """

    def _key_builder(request: Request) -> str:
        return template.value.format(**{arg: request.path_params.get(arg) for arg in args})

    return vary_by_encoding(_key_builder)


def key_builder_from_query(template: StrEnum, *args) -> KeyBuilder:
    """
    Builds a cache key based on the provided template and query parameters.

    Args:
        template (CacheKeys): The template for the cache key.
        *args: Variable number of query parameter names.

    Returns:
        callable: A function that takes a request object and returns the cache key.
    """

    def _key_builder(request: Request) -> str:
        return template.value.format(**{arg: request.query_params.get(arg) for arg in args})

    return vary_by_encoding(_key_builder)


def key_builder_from_path_and_query(
    template: StrEnum, path_args: list[str] | None = None, query_args: list[str] | None = None
) -> KeyBuilder:
    """
    Builds a cache key based on the provided template and IDs.

    Args:
        template (str): The template string containing the placeholders for the IDs.
        path_args (list[str]): The names of the path parameters.
        query_args (list[str]): The names of the query parameters.

    Returns:
        callable: A function that takes a `Request` object and returns the cache key.
    """
    if path_args is None:
        path_args = []
    if query_args is None:
        query_args = []

    def _key_builder(request: Request) -> str:
        params = {arg: request.path_params.get(arg) for arg in path_args}
        params.update({arg: request.query_params.get(arg) for arg in query_args})
        return template.value.format(**params)

    return vary_by_encoding(_key_builder)


def key_builder_from_header(template: StrEnum, *args) -> KeyBuilder:
    """
    Builds a cache key based on the provided template and header parameters.

    Args:
        template (CacheKeys): The template for the cache key.
        *args: Variable number of header parameter names.

    Returns:
        callable: A function that takes a request object and returns the cache key.
    """

    def _key_builder(request: Request) -> str:
        return template.value.format(**{arg: request.headers.get(arg) for arg in args})

    return vary_by_encoding(_key_builder)

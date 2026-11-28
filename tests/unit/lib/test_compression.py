import gzip
from collections.abc import AsyncIterator
from compression import zstd

import brotli
import pytest
from litestar import Litestar, get
from litestar.config.response_cache import ResponseCacheConfig
from litestar.response import Stream
from litestar.stores.memory import MemoryStore
from litestar.testing import TestClient
from SimplyTransport.lib.cache_keys import encoding_aware_default_key_builder
from SimplyTransport.lib.compression import compression_config, negotiate_encoding

BODY = '{"stop": "Abbey Street", "route": "46A"}' * 200

DECODERS = {
    "zstd": zstd.decompress,
    "br": brotli.decompress,
    "gzip": gzip.decompress,
}


@pytest.mark.parametrize(
    ("accept_encoding", "expected"),
    [
        ("gzip, deflate, br, zstd", "zstd"),
        ("zstd;q=0.1, br;q=1.0", "zstd"),
        ("gzip, deflate, br", "br"),
        ("gzip", "gzip"),
        ("ZSTD", "zstd"),
        ("zstd;q=0, br", "br"),
        ("zstd;q=0, br;q=0, gzip;q=0", None),
        ("zstd;q=nonsense, gzip", "gzip"),
        ("deflate", None),
        ("", None),
    ],
)
def test_negotiate_encoding(accept_encoding: str, expected: str | None) -> None:
    assert negotiate_encoding(accept_encoding) == expected


@get("/body", cache=60)
async def cached_body() -> str:
    return BODY


@get("/small")
async def small_body() -> str:
    return "tiny"


@get("/stream")
async def streamed_body() -> Stream:
    async def chunks() -> AsyncIterator[str]:
        for _ in range(5):
            yield BODY

    return Stream(chunks())


def _client() -> TestClient:
    app = Litestar(
        [cached_body, small_body, streamed_body],
        compression_config=compression_config,
        stores={"response_cache": MemoryStore()},
        response_cache_config=ResponseCacheConfig(key_builder=encoding_aware_default_key_builder),
    )
    return TestClient(app)


def _raw_get(client: TestClient, path: str, accept_encoding: str):
    # httpx decodes gzip/br/zstd itself; read the raw bytes so the test checks what was actually sent.
    with client.stream("GET", path, headers={"Accept-Encoding": accept_encoding}) as response:
        return response, b"".join(response.iter_raw())


@pytest.mark.parametrize("encoding", ["zstd", "br", "gzip"])
def test_response_is_compressed_with_negotiated_encoding(encoding: str) -> None:
    with _client() as client:
        response, raw = _raw_get(client, "/body", encoding)

    assert response.headers["content-encoding"] == encoding
    assert "Accept-Encoding" in response.headers["vary"]
    assert DECODERS[encoding](raw).decode() == BODY
    assert len(raw) < len(BODY)


def test_cached_response_is_not_replayed_to_client_with_other_encoding() -> None:
    with _client() as client:
        for encoding in ("zstd", "br", "gzip", "zstd", "br", "gzip"):
            response, raw = _raw_get(client, "/body", encoding)

            assert response.headers["content-encoding"] == encoding
            assert DECODERS[encoding](raw).decode() == BODY

        response, raw = _raw_get(client, "/body", "identity")

    assert "content-encoding" not in response.headers
    assert raw.decode() == BODY


def test_small_response_is_sent_uncompressed() -> None:
    with _client() as client:
        response, raw = _raw_get(client, "/small", "zstd")

    assert "content-encoding" not in response.headers
    assert raw == b"tiny"


@pytest.mark.parametrize("encoding", ["zstd", "br"])
def test_streamed_response_decodes(encoding: str) -> None:
    with _client() as client:
        response, raw = _raw_get(client, "/stream", encoding)

    assert response.headers["content-encoding"] == encoding
    assert DECODERS[encoding](raw).decode() == BODY * 5

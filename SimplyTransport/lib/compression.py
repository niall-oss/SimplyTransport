from __future__ import annotations

from compression.zstd import ZstdCompressor
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from litestar.config.compression import CompressionConfig
from litestar.datastructures import Headers
from litestar.middleware.compression import CompressionMiddleware
from litestar.middleware.compression.brotli_facade import BrotliCompression

if TYPE_CHECKING:
    from io import BytesIO

    from litestar.middleware.compression.facade import CompressionFacade
    from litestar.types import Receive, Scope, Send

ZSTD = "zstd"
BROTLI = "br"
GZIP = "gzip"
IDENTITY = "identity"

# Server preference: zstd for clients that support it, brotli as the fallback, then gzip.
ENCODING_PREFERENCE = (ZSTD, BROTLI, GZIP)

ZSTD_LEVEL = 9
BROTLI_QUALITY = 6


@dataclass(frozen=True)
class ZstdConfig:
    level: int = ZSTD_LEVEL


def _quality(params: str) -> float:
    for param in params.split(";"):
        name, _, value = param.strip().partition("=")
        if name.strip().lower() == "q":
            try:
                return float(value)
            except ValueError:
                return 0.0
    return 1.0


def negotiate_encoding(accept_encoding: str) -> str | None:
    """Pick the preferred encoding the client accepts, or ``None`` to send the body uncompressed."""
    accepted = set()
    for part in accept_encoding.split(","):
        token, _, params = part.partition(";")
        name = token.strip().lower()
        if name and _quality(params) > 0:
            accepted.add(name)
    return next((encoding for encoding in ENCODING_PREFERENCE if encoding in accepted), None)


def request_encoding(accept_encoding: str) -> str:
    """The encoding a response to this request is stored under in the response cache."""
    return negotiate_encoding(accept_encoding) or IDENTITY


class ZstdCompression:
    __slots__ = ("buffer", "compression_encoding", "compressor")

    encoding: ClassVar[str] = ZSTD

    def __init__(self, buffer: BytesIO, compression_encoding: str, config: CompressionConfig) -> None:
        self.buffer = buffer
        self.compression_encoding = compression_encoding
        zstd_config = config.backend_config if isinstance(config.backend_config, ZstdConfig) else ZstdConfig()
        self.compressor = ZstdCompressor(level=zstd_config.level)

    def write(self, body: bytes) -> None:
        # FLUSH_BLOCK so each chunk of a streamed response is decodable as soon as it arrives.
        self.buffer.write(self.compressor.compress(body, mode=ZstdCompressor.FLUSH_BLOCK))

    def close(self) -> None:
        self.buffer.write(self.compressor.flush(mode=ZstdCompressor.FLUSH_FRAME))


class NegotiatedCompression:
    """Facade that compresses with zstd or brotli, whichever the middleware negotiated.

    Litestar's middleware only special-cases gzip and otherwise always builds
    ``config.compression_facade``, so the zstd/brotli choice has to happen here.
    """

    __slots__ = ("_facade",)

    encoding: ClassVar[str] = ZSTD

    def __init__(self, buffer: BytesIO, compression_encoding: str, config: CompressionConfig) -> None:
        facade_class: type[CompressionFacade] = (
            BrotliCompression if compression_encoding == BROTLI else ZstdCompression
        )
        self._facade = facade_class(buffer=buffer, compression_encoding=compression_encoding, config=config)

    def write(self, body: bytes) -> None:
        self._facade.write(body)

    def close(self) -> None:
        self._facade.close()


class NegotiatingCompressionMiddleware(CompressionMiddleware):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        encoding = negotiate_encoding(Headers.from_scope(scope).get("accept-encoding", ""))
        if encoding is None:
            await self.app(scope, receive, send)
            return

        await self.app(
            scope,
            receive,
            self.create_compression_send_wrapper(send=send, compression_encoding=encoding, scope=scope),
        )


compression_config = CompressionConfig(
    backend=ZSTD,
    compression_facade=NegotiatedCompression,
    middleware_class=NegotiatingCompressionMiddleware,
    backend_config=ZstdConfig(),
    brotli_quality=BROTLI_QUALITY,
)

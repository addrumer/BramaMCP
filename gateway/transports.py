import sys
from contextlib import asynccontextmanager
from typing import AsyncContextManager, AsyncIterator, Callable, Dict

import httpx2
from mcp import StdioServerParameters, stdio_client
from mcp.client.session import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

from gateway.config import ServerConfig

# Warstwa transportowa bramy - jedyne miejsce, które wie, JAK połączyć się z serwerem MCP.
# Reszta bramy (router) prosi tylko o gotową sesję MCP przez open_session(config)
# i nie zależy od tego, czy serwer działa przez SSE, Streamable HTTP czy stdio.
#
# Każdy transport to funkcja otwierająca parę strumieni (odczyt, zapis), zarejestrowana
# w słowniku TRANSPORTS. Obsługa nowego transportu = nowa funkcja + wpis w słowniku.

# Limity czasowe połączeń HTTP z serwerami (te same wartości co domyślne w SDK MCP):
# 30 s na nawiązanie połączenia i wysłanie danych, 300 s na odczyt (strumienie mogą długo milczeć).
HTTP_TIMEOUT = httpx2.Timeout(30.0, read=300.0)


@asynccontextmanager
async def _open_sse(config: ServerConfig):
    """Transport HTTP+SSE (starszy wariant z wersji protokołu 2024-11-05)."""
    async with sse_client(config.url, headers=config.headers or None) as streams:
        yield streams


@asynccontextmanager
async def _open_streamable_http(config: ServerConfig):
    """Transport Streamable HTTP (aktualny wariant od wersji protokołu 2025-03-26)."""
    async with httpx2.AsyncClient(headers=config.headers, timeout=HTTP_TIMEOUT) as http_client:
        async with streamable_http_client(config.url, http_client=http_client) as streams:
            yield streams


@asynccontextmanager
async def _open_stdio(config: ServerConfig):
    """Transport stdio - serwer uruchamiany jako proces potomny bramy.

    Komenda "python" oznacza interpreter, którym uruchomiono bramę (sys.executable).
    Dzięki temu serwer stdio napisany w Pythonie widzi te same biblioteki co brama,
    niezależnie od tego, co akurat jest pod nazwą "python" w zmiennej PATH.
    """
    command = sys.executable if config.command == "python" else config.command
    params = StdioServerParameters(command=command, args=config.args, env=config.env, cwd=config.cwd)
    async with stdio_client(params) as streams:
        yield streams


# Rejestr transportów: nazwa z konfiguracji -> funkcja otwierająca połączenie
TRANSPORTS: Dict[str, Callable[[ServerConfig], AsyncContextManager]] = {
    "sse": _open_sse,
    "streamable_http": _open_streamable_http,
    "stdio": _open_stdio,
}


@asynccontextmanager
async def open_session(config: ServerConfig) -> AsyncIterator[ClientSession]:
    """Otwiera zainicjalizowaną sesję MCP z serwerem, wybierając transport z konfiguracji.

    Po wyjściu z bloku `async with` połączenie jest zamykane (a proces stdio kończony).
    """
    open_streams = TRANSPORTS[config.transport]
    async with open_streams(config) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            yield session

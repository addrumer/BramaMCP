from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx2
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from gateway.config import ServerConfig
from gateway.main import app
from gateway.registry import registry
from gateway.transports import negotiate
from tests.conftest import TEST_ADMIN_KEY, TEST_CLIENT_KEY, TEST_WEATHER_BOT_KEY, DirectSessions

# Testy endpointu /mcp (Streamable HTTP dla klientów bramy) z prawdziwym klientem MCP z SDK.
# Klient rozmawia z aplikacją bramy w tym samym procesie (ASGITransport, bez portów sieciowych),
# a serwery za bramą są atrapami - testujemy transport klient-brama, nie backendy.

GATEWAY_URL = "http://gateway/mcp"
BACKEND_TOOLS = {"math": "calculate", "weather": "get_weather"}


# Ile razy brama pobrała listę narzędzi z serwerów-atrap
BACKEND_LISTS = {"count": 0}


class BackendSession:
    def __init__(self, server: str):
        self.server = server

    async def list_tools(self):
        BACKEND_LISTS["count"] += 1
        return ListToolsResult(tools=[Tool(name=BACKEND_TOOLS[self.server], input_schema={"type": "object"})])

    async def call_tool(self, name, arguments):
        return CallToolResult(content=[TextContent(type="text", text=f"{self.server}.{name} {arguments}")])


@asynccontextmanager
async def fake_open_session(config):
    yield BackendSession(httpx2.URL(config.url).host)


@asynccontextmanager
async def running_gateway():
    """Brama z uruchomionym cyklem życia (lifespan) i dwoma serwerami-atrapami.

    Zwykły context manager zamiast fikstury pytest: menedżer Streamable HTTP z SDK używa grupy zadań
    anyio, którą trzeba zamknąć w tym samym zadaniu asyncio, a fikstury asynchroniczne są otwierane
    i zamykane w różnych zadaniach.
    """
    # setup_logging wyłącza propagację logów, przez co inne testy nie widziałyby ich w caplog
    with patch("gateway.main.setup_logging"), patch("gateway.router.session_pool", DirectSessions(fake_open_session)):
        async with app.router.lifespan_context(app):
            for server in BACKEND_TOOLS:
                registry.add_server(server, ServerConfig(transport="streamable_http", url=f"http://{server}/mcp"))
            try:
                yield
            finally:
                for server in BACKEND_TOOLS:
                    registry.remove_server(server)


def http_client(key: str | None = None) -> httpx2.AsyncClient:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers)


@asynccontextmanager
async def mcp_session(key: str, protocol: str = "legacy"):
    """Sesja klienta MCP z SDK połączona z bramą przez Streamable HTTP.

    protocol="legacy": klient starszej generacji (initialize, do 2025-11-25),
    protocol="auto": klient najnowszej generacji (server/discover, 2026-07-28).
    """
    async with http_client(key) as http:
        async with streamable_http_client(GATEWAY_URL, http_client=http) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await negotiate(session, protocol)
                yield session


async def post_jsonrpc(key: str | None, method: str, params: dict | None = None) -> httpx2.Response:
    """Pojedyncze, surowe żądanie JSON-RPC do /mcp (bez klienta SDK)."""
    async with http_client(key) as http:
        return await http.post(
            GATEWAY_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            headers={"Accept": "application/json, text/event-stream"},
        )


@pytest.mark.asyncio
async def test_list_and_call_over_streamable_http():
    """Klient MCP z SDK łączy się z bramą przez Streamable HTTP, listuje i wywołuje narzędzia."""
    async with running_gateway(), mcp_session(TEST_CLIENT_KEY) as session:
        tools = await session.list_tools()
        assert sorted(t.name for t in tools.tools) == ["math__calculate", "weather__get_weather"]

        result = await session.call_tool("math__calculate", {"expression": "2+2"})
        assert not result.is_error
        assert result.content[0].text == "math.calculate {'expression': '2+2'}"


@pytest.mark.asyncio
async def test_permissions_apply_over_streamable_http():
    """Uprawnienia klientów działają tak samo jak przez SSE."""
    async with running_gateway(), mcp_session(TEST_WEATHER_BOT_KEY) as session:
        tools = await session.list_tools()
        assert [t.name for t in tools.tools] == ["weather__get_weather"]

        result = await session.call_tool("math__calculate", {"expression": "2+2"})
        assert result.is_error
        assert result.content[0].text == "Gateway Error: Access denied to tool: math__calculate"


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [None, "wrong-key", TEST_ADMIN_KEY])
async def test_requests_without_client_key_rejected(key):
    """Bez klucza klienta (także z kluczem administratora) endpoint /mcp odpowiada 401."""
    async with running_gateway():
        response = await post_jsonrpc(key, "tools/list")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_stateless_requests_are_independent():
    """Tryb bezstanowy: brama nie tworzy sesji klienta, a każde żądanie jest obsługiwane samodzielnie.

    Pojedyncze żądanie tools/list bez wcześniejszej inicjalizacji działa - może więc trafić do dowolnej
    instancji bramy za load balancerem.
    """
    async with running_gateway():
        init = await post_jsonrpc(TEST_CLIENT_KEY, "initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"},
        })
        response = await post_jsonrpc(TEST_CLIENT_KEY, "tools/list")

    assert init.status_code == 200
    assert "mcp-session-id" not in init.headers
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    names = sorted(t["name"] for t in response.json()["result"]["tools"])
    assert names == ["math__calculate", "weather__get_weather"]


@pytest.mark.asyncio
async def test_endpoint_unavailable_before_start():
    """Przed uruchomieniem cyklu życia aplikacji /mcp odpowiada 503 zamiast błędu serwera."""
    response = await post_jsonrpc(TEST_CLIENT_KEY, "tools/list")
    assert response.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol, expected_version", [("legacy", "2025-11-25"), ("auto", "2026-07-28")])
async def test_clients_of_both_protocol_generations(protocol, expected_version):
    """Brama obsługuje klientów obu generacji protokołu MCP, z tymi samymi uprawnieniami."""
    async with running_gateway(), mcp_session(TEST_WEATHER_BOT_KEY, protocol) as session:
        assert session.protocol_version == expected_version
        assert session.server_info.name == "MCP Gateway"
        tools = await session.list_tools()
        assert [t.name for t in tools.tools] == ["weather__get_weather"]
        result = await session.call_tool("math__calculate", {"expression": "2+2"})
        assert result.is_error
        assert "Access denied" in result.content[0].text


@pytest.mark.asyncio
async def test_modern_client_call_costs_one_rate_limit_check_and_no_backend_listing():
    """Klient 2026-07-28: SDK przy każdym tools/call wywołuje handler tools/list bramy (sprawdzenie
    nagłówków względem schematu). To nie może zużywać limitu klienta ani odpytywać serwerów za każdym razem."""
    checks = []

    def counting_check(client_name, limit):
        checks.append(client_name)
        return 0

    BACKEND_LISTS["count"] = 0
    with patch("gateway.router.rate_limiter.check", counting_check):
        async with running_gateway(), mcp_session(TEST_CLIENT_KEY, "auto") as session:
            await session.list_tools()
            for _ in range(5):
                result = await session.call_tool("math__calculate", {"expression": "2+2"})
                assert not result.is_error

    assert len(checks) == 6  # 1 listowanie + 5 wywołań, bez wewnętrznych listowań SDK
    assert BACKEND_LISTS["count"] == 2  # po jednym pobraniu listy z każdego z dwóch serwerów

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from mcp.types import ListToolsResult, PaginatedRequestParams, Tool
from starlette.datastructures import Headers

from gateway.config import RateLimitConfig, ServerConfig
from gateway.rate_limit import RateLimiter
from gateway.registry import registry
from gateway.router import is_schema_lookup, list_tools_handler
from gateway.security import CLIENT_SCOPE_KEY, Client
from gateway.tool_cache import ToolCache
from tests.conftest import DirectSessions

CONFIG = ServerConfig(transport="streamable_http", url="http://mock/mcp")


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Fetcher:
    """Atrapa pobierania listy z serwera: liczy wywołania, może zwrócić niepowodzenie (None)."""

    def __init__(self, delay: float = 0.0):
        self.calls = 0
        self.delay = delay
        self.fail = False

    async def __call__(self):
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            return None
        return [Tool(name=f"math__tool_{self.calls}", input_schema={"type": "object"})]


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def cache(clock):
    return ToolCache(ttl=30, failure_ttl=10, clock=clock)


# --- Pamięć podręczna ---

@pytest.mark.asyncio
async def test_list_reused_until_expiry(cache, clock):
    fetch = Fetcher()
    first = await cache.get("math", CONFIG, fetch)
    clock.now += 29
    assert await cache.get("math", CONFIG, fetch) is first
    assert fetch.calls == 1

    clock.now += 2  # po 31 s lista jest pobierana ponownie
    assert [t.name for t in await cache.get("math", CONFIG, fetch)] == ["math__tool_2"]
    assert fetch.calls == 2


@pytest.mark.asyncio
async def test_failure_remembered_for_shorter_time(cache, clock):
    """Niedostępny serwer jest pomijany od razu, zamiast przy każdym listowaniu czekać na limit czasu."""
    fetch = Fetcher()
    fetch.fail = True
    assert await cache.get("math", CONFIG, fetch) == []
    clock.now += 9
    assert await cache.get("math", CONFIG, fetch) == []
    assert fetch.calls == 1

    fetch.fail = False
    clock.now += 2  # po 11 s brama próbuje ponownie
    assert len(await cache.get("math", CONFIG, fetch)) == 1
    assert fetch.calls == 2


@pytest.mark.asyncio
async def test_config_change_fetches_again(cache):
    fetch = Fetcher()
    await cache.get("math", CONFIG, fetch)
    await cache.get("math", CONFIG.model_copy(update={"url": "http://other/mcp"}), fetch)
    assert fetch.calls == 2


@pytest.mark.asyncio
async def test_discard(cache):
    fetch = Fetcher()
    await cache.get("math", CONFIG, fetch)
    cache.discard("math")
    await cache.get("math", CONFIG, fetch)
    assert fetch.calls == 2


@pytest.mark.asyncio
async def test_concurrent_requests_share_one_fetch(cache):
    fetch = Fetcher(delay=0.05)
    results = await asyncio.gather(*(cache.get("math", CONFIG, fetch) for _ in range(10)))
    assert fetch.calls == 1
    assert all(r is results[0] for r in results)


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_cancel_fetch(cache):
    """Przerwanie jednego czekającego nie przerywa pobrania, na które czekają inni."""
    fetch = Fetcher(delay=0.05)
    first = asyncio.create_task(cache.get("math", CONFIG, fetch))
    second = asyncio.create_task(cache.get("math", CONFIG, fetch))
    await asyncio.sleep(0.01)
    first.cancel()
    assert len(await second) == 1
    assert fetch.calls == 1


@pytest.mark.asyncio
async def test_zero_ttl_disables_cache(clock):
    cache = ToolCache(ttl=0, failure_ttl=0, clock=clock)
    fetch = Fetcher()
    for _ in range(3):
        await cache.get("math", CONFIG, fetch)
    assert fetch.calls == 3


# --- Router: lista z pamięci podręcznej ---

class CountingSession:
    def __init__(self):
        self.lists = 0

    async def list_tools(self):
        self.lists += 1
        return ListToolsResult(tools=[Tool(name="calculate", input_schema={"type": "object"})])


def context(client, path="/mcp", headers=None):
    request = SimpleNamespace(scope={CLIENT_SCOPE_KEY: client, "path": path}, headers=Headers(headers or {}))
    return SimpleNamespace(request=request)


ASSISTANT = Client(name="assistant", key="k", allowed_tools=("*",), rate_limit=RateLimitConfig(calls=2, period=60))
UNLIMITED = Client(name="assistant", key="k", allowed_tools=("*",))
SCHEMA_LOOKUP_HEADERS = {"mcp-protocol-version": "2026-07-28", "mcp-method": "tools/call"}


@pytest.fixture
def backend():
    session = CountingSession()

    @asynccontextmanager
    async def open_session(config):
        yield session

    registry.add_server("math", CONFIG)
    with patch("gateway.router.session_pool", DirectSessions(open_session)):
        yield session
    registry.remove_server("math")


@pytest.mark.asyncio
async def test_router_lists_backend_once(backend):
    for _ in range(5):
        result = await list_tools_handler(context(UNLIMITED), PaginatedRequestParams())
        assert [t.name for t in result.tools] == ["math__calculate"]
    assert backend.lists == 1


# --- Wewnętrzne listowanie SDK przy tools/call (wersja 2026-07-28) ---

@pytest.mark.parametrize("path, headers, expected", [
    ("/mcp", SCHEMA_LOOKUP_HEADERS, True),
    ("/mcp", {"mcp-protocol-version": "2026-07-28", "mcp-method": "tools/list"}, False),  # zwykłe listowanie
    # Starsze wersje nie mają tego mechanizmu, a SDK nie sprawdza w nich nagłówka Mcp-Method
    ("/mcp", {"mcp-protocol-version": "2025-11-25", "mcp-method": "tools/call"}, False),
    ("/mcp", {}, False),
    # Na /sse klient mógłby podrobić nagłówki, żeby ominąć limit listowania
    ("/messages", SCHEMA_LOOKUP_HEADERS, False),
])
def test_schema_lookup_detection(path, headers, expected):
    assert is_schema_lookup(context(ASSISTANT, path, headers)) is expected


@pytest.mark.asyncio
async def test_schema_lookup_does_not_use_rate_limit(backend):
    """Listowanie towarzyszące tools/call nie zużywa limitu klienta - zużyje go samo wywołanie."""
    limiter = RateLimiter(clock=FakeClock())
    with patch("gateway.router.rate_limiter", limiter):
        for _ in range(5):
            await list_tools_handler(context(ASSISTANT, headers=SCHEMA_LOOKUP_HEADERS), PaginatedRequestParams())
        # Limit (2 żądania) jest nadal nietknięty
        assert limiter.check("assistant", ASSISTANT.rate_limit) == 0
        assert limiter.check("assistant", ASSISTANT.rate_limit) == 0
        assert limiter.check("assistant", ASSISTANT.rate_limit) > 0

from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolRequestParams, CallToolResult, PaginatedRequestParams, TextContent
from pydantic import ValidationError

from gateway.config import GatewayConfig, RateLimitConfig, ServerConfig
from gateway.rate_limit import RateLimiter
from gateway.registry import registry
from gateway.router import RATE_LIMITED, call_tool_handler, list_tools_handler
from gateway.security import Client, load_access_control
from tests.conftest import DirectSessions, context_for


class FakeClock:
    """Zegar sterowany ręcznie - testy przesuwają czas zamiast naprawdę czekać."""
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float):
        self.now += seconds


TWO_PER_MINUTE = RateLimitConfig(calls=2, period=60)


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def limiter(clock):
    return RateLimiter(clock=clock)


# --- Algorytm kubełka z żetonami ---

def test_no_limit_always_allows(limiter):
    assert all(limiter.check("c", None) == 0 for _ in range(1000))


def test_burst_up_to_capacity_then_reject(limiter):
    """Pełny kubełek pozwala na `calls` żądań naraz, kolejne jest odrzucane."""
    assert limiter.check("c", TWO_PER_MINUTE) == 0
    assert limiter.check("c", TWO_PER_MINUTE) == 0
    # Żeton dosypuje się co 60 / 2 = 30 s
    assert limiter.check("c", TWO_PER_MINUTE) == pytest.approx(30.0)


def test_tokens_refill_over_time(limiter, clock):
    limiter.check("c", TWO_PER_MINUTE)
    limiter.check("c", TWO_PER_MINUTE)

    clock.advance(10)
    assert limiter.check("c", TWO_PER_MINUTE) == pytest.approx(20.0)  # do pełnego żetonu brakuje 20 s

    clock.advance(20)
    assert limiter.check("c", TWO_PER_MINUTE) == 0  # po 30 s jest jeden żeton


def test_refill_does_not_exceed_capacity(limiter, clock):
    """Długa bezczynność nie pozwala na zebranie więcej żetonów niż pojemność kubełka."""
    limiter.check("c", TWO_PER_MINUTE)
    clock.advance(3600)
    assert limiter.check("c", TWO_PER_MINUTE) == 0
    assert limiter.check("c", TWO_PER_MINUTE) == 0
    assert limiter.check("c", TWO_PER_MINUTE) > 0


def test_clients_have_separate_buckets(limiter):
    """Wyczerpanie limitu przez jednego klienta nie wpływa na innych."""
    limiter.check("a", TWO_PER_MINUTE)
    limiter.check("a", TWO_PER_MINUTE)
    assert limiter.check("a", TWO_PER_MINUTE) > 0
    assert limiter.check("b", TWO_PER_MINUTE) == 0


# --- Konfiguracja ---

@pytest.mark.parametrize("data", [
    {"calls": 0, "period": 60},
    {"calls": 10, "period": 0},
    {"calls": -1, "period": 60},
    {"calls": 10},
    {"calls": 10, "period": 60, "burst": 5},
])
def test_invalid_rate_limit_config(data):
    with pytest.raises(ValidationError):
        RateLimitConfig(**data)


def test_rate_limit_loaded_into_client(monkeypatch):
    monkeypatch.setenv("GATEWAY_ADMIN_KEY", "admin")
    monkeypatch.setenv("KEY_A", "key-a")
    config = GatewayConfig(clients={"a": {"key_env": "KEY_A", "rate_limit": {"calls": 5, "period": 10}}})
    client = load_access_control(config).clients[0]
    assert client.rate_limit == RateLimitConfig(calls=5, period=10)


# --- Integracja z routerem bramy ---

LIMITED_BOT = Client(name="limited_bot", key="k", allowed_tools=("math__*",), rate_limit=TWO_PER_MINUTE)


class MockSession:
    async def call_tool(self, name, arguments):
        return CallToolResult(content=[TextContent(type="text", text="ok")])


@asynccontextmanager
async def fake_open_session(config):
    yield MockSession()


@pytest.fixture
def gateway(limiter):
    """Router bramy z podmienionym limiterem (sterowanym zegarem) i serwerem bez prawdziwych połączeń."""
    registry.add_server("math", ServerConfig(transport="streamable_http", url="http://mock/mcp"))
    with patch("gateway.router.rate_limiter", limiter), patch("gateway.router.session_pool", DirectSessions(fake_open_session)):
        yield
    registry.remove_server("math")


async def call(client, name="math__calculate"):
    return await call_tool_handler(context_for(client), CallToolRequestParams(name=name, arguments={}))


@pytest.mark.asyncio
async def test_tools_call_rate_limited(gateway, clock):
    """Po wyczerpaniu limitu wywołanie zwraca błąd z czasem do ponownej próby, a potem znów działa."""
    assert (await call(LIMITED_BOT)).content[0].text == "ok"
    assert (await call(LIMITED_BOT)).content[0].text == "ok"

    limited = await call(LIMITED_BOT)
    assert limited.is_error
    assert limited.content[0].text == "Gateway Error: Rate limit exceeded, retry in 30.0 s"

    clock.advance(30)
    assert (await call(LIMITED_BOT)).content[0].text == "ok"


@pytest.mark.asyncio
async def test_denied_calls_consume_limit(gateway):
    """Wywołania odrzucone z braku uprawnień też zużywają limit (ochrona przed sondowaniem nazw)."""
    assert "Access denied" in (await call(LIMITED_BOT, "weather__get_weather")).content[0].text
    assert "Access denied" in (await call(LIMITED_BOT, "weather__get_weather")).content[0].text
    assert "Rate limit exceeded" in (await call(LIMITED_BOT)).content[0].text


@pytest.mark.asyncio
async def test_tools_list_rate_limited(gateway):
    """Listowanie też zużywa limit; po jego wyczerpaniu klient dostaje błąd protokołu, a nie pustą listę."""
    await call(LIMITED_BOT)
    await call(LIMITED_BOT)

    with patch("gateway.router.get_server_tools", return_value=[]):
        with pytest.raises(MCPError) as error:
            await list_tools_handler(context_for(LIMITED_BOT), PaginatedRequestParams())

    assert error.value.error.code == RATE_LIMITED
    assert "Rate limit exceeded" in error.value.error.message

from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from mcp.types import CallToolRequestParams, CallToolResult, TextContent

from gateway.config import ServerConfig
from gateway.main import app
from gateway.metrics import OTHER_KEY, MetricsRegistry, percentile
from gateway.registry import registry
from gateway.router import call_tool_handler
from tests.conftest import ASSISTANT, TEST_ADMIN_KEY, WEATHER_BOT, DirectSessions, context_for

# --- Rejestr metryk ---

def test_percentile_nearest_rank():
    values = [float(v) for v in range(1, 101)]  # 1..100
    assert percentile(values, 50) == 50.0
    assert percentile(values, 95) == 95.0
    assert percentile(values, 99) == 99.0
    assert percentile([7.0], 99) == 7.0
    assert percentile([], 50) is None


def test_record_call_counts_per_dimension():
    metrics = MetricsRegistry()
    metrics.record_call("ok", 10.0, client="assistant", server="math", tool="math__calculate")
    metrics.record_call("tool_error", 20.0, client="assistant", server="math", tool="math__calculate")
    metrics.record_call("timeout", 30.0, client="weather_bot", server="weather", tool="weather__get_weather")

    stats = metrics.get_stats()
    assert stats["total"]["calls"] == 3
    # tool_error to błąd narzędzia, nie bramy - nie liczy się do errors
    assert stats["total"]["errors"] == 1
    assert stats["total"]["statuses"] == {"ok": 1, "timeout": 1, "tool_error": 1}
    assert stats["clients"]["assistant"]["calls"] == 2
    assert stats["clients"]["weather_bot"]["errors"] == 1
    assert stats["servers"]["math"]["latency_ms"]["max"] == 20.0
    assert stats["servers"]["weather"]["statuses"] == {"timeout": 1}
    assert set(stats["tools"]) == {"math__calculate", "weather__get_weather"}
    assert stats["tools"]["math__calculate"]["latency_ms"]["p50"] == 10.0


def test_rejected_calls_do_not_create_server_or_tool_keys():
    """Odrzucone wywołanie liczy się łącznie i per klient, ale nazwa od klienta nie tworzy kluczy."""
    metrics = MetricsRegistry()
    metrics.record_call("denied", 0.1, client="weather_bot")
    metrics.record_call("unknown_server", 0.1, client="assistant")

    stats = metrics.get_stats()
    assert stats["total"]["calls"] == 2
    assert stats["total"]["errors"] == 2
    assert stats["clients"]["weather_bot"]["statuses"] == {"denied": 1}
    assert stats["servers"] == {}
    assert stats["tools"] == {}
    # Czas odrzuconych wywołań nie zaniża rozkładu opóźnień
    assert stats["total"]["latency_ms"]["samples"] == 0
    assert stats["total"]["latency_ms"]["p50"] is None


def test_latency_window_is_bounded():
    """Percentyle liczone są z ostatnich wywołań, a pamięć nie rośnie z liczbą wywołań."""
    metrics = MetricsRegistry(window=10)
    for latency in range(1, 101):  # 1..100 ms
        metrics.record_call("ok", float(latency), client="assistant", server="math", tool="math__calculate")

    total = metrics.get_stats()["total"]
    assert total["calls"] == 100  # liczniki obejmują wszystkie wywołania
    assert total["latency_ms"]["samples"] == 10
    assert total["latency_ms"]["p50"] == 95.0  # mediana z ostatnich 10 (91..100)
    assert len(metrics.total.latencies) == 10


def test_number_of_keys_is_bounded():
    """Nadmiarowe nazwy narzędzi trafiają do wspólnego klucza zamiast zajmować pamięć."""
    metrics = MetricsRegistry(max_keys=3)
    for i in range(10):
        metrics.record_call("tool_error", 1.0, client="assistant", server="math", tool=f"math__fake_{i}")

    tools = metrics.get_stats()["tools"]
    assert len(tools) == 4  # 3 nazwy + wspólny klucz dla pozostałych
    assert tools[OTHER_KEY]["calls"] == 7
    assert sum(tool["calls"] for tool in tools.values()) == 10


def test_empty_metrics():
    stats = MetricsRegistry().get_stats()
    assert stats["total"] == {
        "calls": 0, "errors": 0, "error_rate": 0.0, "statuses": {},
        "latency_ms": {"samples": 0, "avg": None, "p50": None, "p95": None, "p99": None, "max": None},
    }
    assert stats["clients"] == stats["servers"] == stats["tools"] == {}


# --- Metryki zapisywane przez router ---

@pytest.fixture
def metrics():
    fresh = MetricsRegistry()
    registry.add_server("math", ServerConfig(transport="streamable_http", url="http://mock-math/mcp"))
    with patch("gateway.router.metrics_registry", fresh):
        yield fresh
    registry.remove_server("math")


def session_returning(result):
    class FakeSession:
        async def call_tool(self, name, arguments):
            return result

    @asynccontextmanager
    async def open_session(config):
        yield FakeSession()
    return DirectSessions(open_session)


async def call(client, name):
    return await call_tool_handler(context_for(client), CallToolRequestParams(name=name, arguments={}))


@pytest.mark.asyncio
async def test_router_records_forwarded_call(metrics):
    ok = CallToolResult(content=[TextContent(type="text", text="4")])
    with patch("gateway.router.session_pool", session_returning(ok)):
        await call(ASSISTANT, "math__calculate")

    stats = metrics.get_stats()
    assert stats["total"]["statuses"] == {"ok": 1}
    assert stats["clients"]["assistant"]["calls"] == 1
    assert stats["servers"]["math"]["calls"] == 1
    assert stats["tools"]["math__calculate"]["latency_ms"]["samples"] == 1


@pytest.mark.asyncio
async def test_router_records_rejected_calls_without_server_keys(metrics):
    await call(WEATHER_BOT, "math__calculate")          # brak uprawnień
    await call(ASSISTANT, "nonexistent__tool")          # nieznany serwer
    await call(ASSISTANT, "no_prefix")                  # błędna nazwa

    stats = metrics.get_stats()
    assert stats["total"]["statuses"] == {"denied": 1, "invalid_name": 1, "unknown_server": 1}
    assert stats["clients"]["weather_bot"]["statuses"] == {"denied": 1}
    assert stats["servers"] == {}
    assert stats["tools"] == {}


@pytest.mark.asyncio
async def test_router_records_backend_failure_per_server(metrics):
    @asynccontextmanager
    async def failing_open_session(config):
        raise ConnectionError("backend down")
        yield

    with patch("gateway.router.session_pool", DirectSessions(failing_open_session)):
        await call(ASSISTANT, "math__calculate")

    server = metrics.get_stats()["servers"]["math"]
    assert server["errors"] == 1
    assert server["error_rate"] == 1.0
    assert server["statuses"] == {"error": 1}


def test_metrics_endpoint_returns_breakdown():
    response = TestClient(app).get("/api/metrics", headers={"Authorization": f"Bearer {TEST_ADMIN_KEY}"})
    assert response.status_code == 200
    assert set(response.json()) == {"latency_window", "total", "clients", "servers", "tools"}

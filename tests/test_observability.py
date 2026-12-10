import json
import logging
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from mcp.types import CallToolRequestParams, CallToolResult, PaginatedRequestParams, TextContent

from gateway.config import ServerConfig
from gateway.main import app
from gateway.observability import JsonFormatter, mask_payload
from gateway.registry import registry
from gateway.router import call_tool_handler, list_tools_handler
from tests.conftest import ASSISTANT, WEATHER_BOT, DirectSessions, context_for

# --- Maskowanie danych wrażliwych ---

@pytest.mark.parametrize("key", ["password", "api_key", "apiKey", "API-KEY", "access_token", "Authorization",
                                 "client_secret", "session_id", "pin", "PESEL", "credit_card_number"])
def test_sensitive_keys_masked(key):
    assert mask_payload({key: "value"}) == {key: "***"}


def test_regular_keys_kept():
    assert mask_payload({"city": "Kraków", "expression": "2+2", "count": 3}) == {
        "city": "Kraków", "expression": "2+2", "count": 3,
    }


def test_nested_structures_masked():
    data = {"user": {"name": "Jan", "password": "x"}, "items": [{"token": "t", "id": 1}]}
    assert mask_payload(data) == {"user": {"name": "Jan", "password": "***"}, "items": [{"token": "***", "id": 1}]}


def test_sensitive_values_masked_in_innocent_fields():
    """Tokeny i adresy e-mail są wycinane także z pól o zwykłych nazwach."""
    masked = mask_payload({
        "header": "Bearer abc.def.ghi",
        "note": "napisz do jan.kowalski@example.com",
        "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig",
    })
    assert masked == {"header": "Bearer ***", "note": "napisz do <email>", "jwt": "<jwt>"}


def test_long_strings_truncated():
    masked = mask_payload({"text": "a" * 1000})
    assert masked["text"].startswith("a" * 200)
    assert masked["text"].endswith("...(+800 znaków)")


def test_deep_nesting_limited():
    data = {"a": {"b": {"c": {"d": {"e": {"f": {"g": "deep"}}}}}}}
    assert "deep" not in json.dumps(mask_payload(data))


def test_original_payload_not_modified():
    data = {"password": "x"}
    mask_payload(data)
    assert data == {"password": "x"}


# --- Format logu ---

def test_json_formatter_one_line_with_fields():
    record = logging.LogRecord("gateway", logging.INFO, __file__, 1, "tool_call", None, None)
    record.fields = {"client": "bot", "status": "ok", "latency_ms": 12.5}
    line = JsonFormatter().format(record)
    assert "\n" not in line
    data = json.loads(line)
    assert data["event"] == "tool_call"
    assert data["level"] == "INFO"
    assert data["client"] == "bot"
    assert data["latency_ms"] == 12.5
    assert "ts" in data


# --- Zdarzenia zapisywane przez bramę ---

def events(caplog, name):
    """Pola wszystkich zarejestrowanych zdarzeń o podanej nazwie."""
    return [r.fields for r in caplog.records if r.name == "gateway" and r.getMessage() == name]


class MockSession:
    async def call_tool(self, name, arguments):
        return CallToolResult(content=[TextContent(type="text", text="wynik z danymi użytkownika")])


@asynccontextmanager
async def fake_open_session(config):
    yield MockSession()


@pytest.fixture
def math_server():
    registry.add_server("math", ServerConfig(transport="streamable_http", url="http://mock/mcp"))
    with patch("gateway.router.session_pool", DirectSessions(fake_open_session)):
        yield
    registry.remove_server("math")


@pytest.mark.asyncio
async def test_tool_call_logged_with_masked_arguments(caplog, math_server):
    """Udane wywołanie: jeden wpis z klientem, narzędziem, czasem i zamaskowanymi argumentami."""
    caplog.set_level(logging.INFO, logger="gateway")
    await call_tool_handler(context_for(ASSISTANT), CallToolRequestParams(
        name="math__calculate", arguments={"expression": "2+2", "api_key": "super-secret"},
    ))

    [entry] = events(caplog, "tool_call")
    assert entry["client"] == "assistant"
    assert entry["tool"] == "math__calculate"
    assert entry["server"] == "math"
    assert entry["status"] == "ok"
    assert entry["latency_ms"] >= 0
    assert entry["arguments"] == {"expression": "2+2", "api_key": "***"}
    assert len(entry["request_id"]) == 12
    # Ani klucz z argumentów, ani treść wyniku narzędzia nie trafiają do logu
    assert "super-secret" not in caplog.text
    assert "wynik z danymi" not in caplog.text


@pytest.mark.asyncio
async def test_denied_call_logged(caplog, math_server):
    caplog.set_level(logging.INFO, logger="gateway")
    await call_tool_handler(context_for(WEATHER_BOT), CallToolRequestParams(name="math__calculate", arguments={}))

    [entry] = events(caplog, "tool_call")
    assert entry["client"] == "weather_bot"
    assert entry["status"] == "denied"
    assert [r.levelname for r in caplog.records if r.getMessage() == "tool_call"] == ["WARNING"]


@pytest.mark.asyncio
async def test_unexpected_error_logged_with_request_id_and_traceback(caplog):
    """Nieoczekiwany błąd: klient dostaje request_id, a log zawiera szczegóły i ślad stosu."""
    registry.add_server("math", ServerConfig(transport="streamable_http", url="http://mock/mcp"))

    @asynccontextmanager
    async def failing_open_session(config):
        raise ConnectionError("connection refused: http://internal-host")
        yield

    caplog.set_level(logging.INFO, logger="gateway")
    try:
        with patch("gateway.router.session_pool", DirectSessions(failing_open_session)):
            result = await call_tool_handler(context_for(ASSISTANT), CallToolRequestParams(name="math__calculate", arguments={}))
    finally:
        registry.remove_server("math")

    [entry] = events(caplog, "tool_call")
    assert entry["status"] == "error"
    assert entry["request_id"] in result.content[0].text
    assert "internal-host" in entry["error"]            # szczegóły są w logu...
    assert "internal-host" not in result.content[0].text  # ...ale nie w odpowiedzi dla klienta
    [record] = [r for r in caplog.records if r.getMessage() == "tool_call"]
    assert record.levelname == "ERROR"
    assert record.exc_info is not None


@pytest.mark.asyncio
async def test_tools_list_logged(caplog):
    caplog.set_level(logging.INFO, logger="gateway")
    with patch("gateway.router.get_server_tools", return_value=[]):
        await list_tools_handler(context_for(ASSISTANT), PaginatedRequestParams())
    [entry] = events(caplog, "tools_list")
    assert entry["client"] == "assistant"
    assert entry["status"] == "ok"
    assert entry["tools"] == 0


def test_failed_authentication_logged_without_key(caplog):
    """Nieudane logowanie (MCP i API administracyjne) jest zapisywane, ale bez podanego klucza."""
    caplog.set_level(logging.INFO, logger="gateway")
    client = TestClient(app)
    client.get("/sse", headers={"Authorization": "Bearer guessed-key-123"})
    client.get("/api/servers", headers={"Authorization": "Bearer guessed-key-456"})

    entries = events(caplog, "auth_failed")
    assert [e["area"] for e in entries] == ["mcp", "admin"]
    assert "guessed-key" not in caplog.text

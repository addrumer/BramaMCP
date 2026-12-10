import re
import pytest
from contextlib import asynccontextmanager
from unittest.mock import patch
from mcp.types import Tool, CallToolRequestParams, CallToolResult, ListToolsResult, PaginatedRequestParams, TextContent
from gateway.router import list_tools_handler, call_tool_handler, get_server_tools
from gateway.registry import registry
from gateway.config import ServerConfig
from tests.conftest import ASSISTANT, WEATHER_BOT, DirectSessions, context_for

WEATHER_CONFIG = ServerConfig(transport="sse", url="http://mock-weather/sse")
MATH_CONFIG = ServerConfig(transport="streamable_http", url="http://mock-math/mcp")

@pytest.fixture(autouse=True)
def setup_registry():
    """Przygotowuje rejestr serwerów przed każdym testem."""
    registry.add_server("weather", WEATHER_CONFIG)
    registry.add_server("math", MATH_CONFIG)
    yield
    registry.remove_server("weather")
    registry.remove_server("math")

def fake_open_session(session, opened_with: list | None = None):
    """Atrapa otwierania sesji - zwraca podaną sesję zamiast łączyć się z serwerem.

    Jeśli podano listę `opened_with`, zapisuje do niej konfiguracje, z którymi otwierano sesje.
    """
    @asynccontextmanager
    async def _open_session(config):
        if opened_with is not None:
            opened_with.append(config)
        yield session
    return _open_session

@pytest.mark.asyncio
async def test_tools_list_routing():
    """Testuje agregację narzędzi (z prefiksami) z wielu backendów."""
    seen_configs = {}

    async def mock_get_server_tools(server_name: str, config: ServerConfig):
        seen_configs[server_name] = config
        if server_name == "weather":
            # get_server_tools w routerze samo dodaje prefiksy, więc mock zwraca je już dodane
            return [Tool(name="weather__get_weather", description="Weather tool", inputSchema={"type": "object", "properties": {}})]
        elif server_name == "math":
            return [Tool(name="math__calculate", description="Math tool", inputSchema={"type": "object", "properties": {}})]
        return []

    with patch("gateway.router.get_server_tools", side_effect=mock_get_server_tools):
        response = await list_tools_handler(context_for(ASSISTANT), PaginatedRequestParams())

    tool_names = [t.name for t in response.tools]
    assert "weather__get_weather" in tool_names
    assert "math__calculate" in tool_names
    assert len(tool_names) == 2
    # Każdy serwer jest odpytywany ze swoją pełną konfiguracją (w tym transportem)
    assert seen_configs == {"weather": WEATHER_CONFIG, "math": MATH_CONFIG}

@pytest.mark.asyncio
async def test_tools_call_routing():
    """Testuje routing wywołania pojedynczego narzędzia do właściwego backendu."""

    class MockSession:
        async def call_tool(self, name, arguments):
            # Upewniamy się, że prefiks został prawidłowo usunięty przed przekazaniem zapytania
            assert name == "calculate"
            assert arguments == {"expression": "2 + 2"}
            return CallToolResult(content=[TextContent(type="text", text="4")])

    opened_with = []
    with patch("gateway.router.session_pool", DirectSessions(fake_open_session(MockSession(), opened_with))):
        result = await call_tool_handler(context_for(ASSISTANT), CallToolRequestParams(
            name="math__calculate",
            arguments={"expression": "2 + 2"}
        ))

    assert len(result.content) == 1
    assert result.content[0].text == "4"
    # Sesja została otwarta z konfiguracją serwera "math" (a nie np. "weather")
    assert opened_with == [MATH_CONFIG]

@pytest.mark.asyncio
async def test_tools_call_unknown_server():
    """Wywołanie narzędzia nieznanego serwera zwraca czytelny błąd (isError=True)."""
    result = await call_tool_handler(context_for(ASSISTANT), CallToolRequestParams(name="nope__tool", arguments={}))
    assert result.is_error
    assert "Server not found in registry: nope" in result.content[0].text

@pytest.mark.asyncio
async def test_tools_call_missing_prefix():
    """Nazwa narzędzia bez prefiksu serwera jest odrzucana."""
    result = await call_tool_handler(context_for(ASSISTANT), CallToolRequestParams(name="calculate", arguments={}))
    assert result.is_error
    assert "missing prefix" in result.content[0].text

@pytest.mark.asyncio
async def test_tools_call_hides_backend_error_details():
    """Szczegóły awarii backendu (np. wewnętrzny adres) nie trafiają do klienta."""

    @asynccontextmanager
    async def failing_open_session(config):
        raise ConnectionError("connection refused: http://mock-math")
        yield  # nieosiągalne - wymagane, by funkcja była generatorem

    with patch("gateway.router.session_pool", DirectSessions(failing_open_session)):
        result = await call_tool_handler(context_for(ASSISTANT), CallToolRequestParams(name="math__calculate", arguments={}))

    assert result.is_error
    # Klient dostaje ogólny komunikat z identyfikatorem żądania (do odszukania szczegółów w logu)
    assert re.fullmatch(r"Gateway Error: tool call failed \(request_id=[0-9a-f]{12}\)", result.content[0].text)
    assert "mock-math" not in result.content[0].text

@pytest.mark.asyncio
async def test_get_server_tools_adds_prefix_and_keeps_fields():
    """get_server_tools dodaje prefiks serwera i nie gubi pól narzędzia (opis, schemat)."""
    backend_tool = Tool(
        name="calculate",
        description="Math tool",
        inputSchema={"type": "object", "properties": {"expression": {"type": "string"}}},
    )

    class MockSession:
        async def list_tools(self):
            return ListToolsResult(tools=[backend_tool])

    with patch("gateway.router.session_pool", DirectSessions(fake_open_session(MockSession()))):
        tools = await get_server_tools("math", MATH_CONFIG)

    assert len(tools) == 1
    assert tools[0].name == "math__calculate"
    assert tools[0].description == "Math tool"
    assert tools[0].input_schema == backend_tool.input_schema

@pytest.mark.asyncio
async def test_get_server_tools_isolates_backend_failure():
    """Awaria jednego backendu daje pustą listę jego narzędzi zamiast wyjątku."""

    @asynccontextmanager
    async def failing_open_session(config):
        raise ConnectionError("backend down")
        yield

    with patch("gateway.router.session_pool", DirectSessions(failing_open_session)):
        tools = await get_server_tools("math", MATH_CONFIG)

    assert tools == []


# --- Kontrola dostępu (Least Privilege) ---

async def mock_tools_of_all_servers(server_name: str, config: ServerConfig):
    """Każdy serwer zwraca jedno narzędzie z prefiksem (jak prawdziwe get_server_tools)."""
    names = {"weather": "weather__get_weather", "math": "math__calculate"}
    return [Tool(name=names[server_name], inputSchema={"type": "object"})]

@pytest.mark.asyncio
async def test_tools_list_filtered_by_permissions():
    """Klient widzi wyłącznie narzędzia, do których ma uprawnienia."""
    with patch("gateway.router.get_server_tools", side_effect=mock_tools_of_all_servers):
        full = await list_tools_handler(context_for(ASSISTANT), PaginatedRequestParams())
        limited = await list_tools_handler(context_for(WEATHER_BOT), PaginatedRequestParams())

    assert sorted(t.name for t in full.tools) == ["math__calculate", "weather__get_weather"]
    assert [t.name for t in limited.tools] == ["weather__get_weather"]

@pytest.mark.asyncio
async def test_tools_list_without_client_is_empty():
    """Brak uwierzytelnionego klienta w kontekście = pusta lista (domyślnie odmawiaj)."""
    with patch("gateway.router.get_server_tools", side_effect=mock_tools_of_all_servers):
        result = await list_tools_handler(None, PaginatedRequestParams())
    assert result.tools == []

@pytest.mark.asyncio
async def test_tools_call_denied_without_permission():
    """Wywołanie narzędzia spoza uprawnień jest blokowane, zanim brama połączy się z serwerem."""
    opened_with = []
    with patch("gateway.router.session_pool", DirectSessions(fake_open_session(object(), opened_with))):
        result = await call_tool_handler(context_for(WEATHER_BOT), CallToolRequestParams(
            name="math__calculate", arguments={"expression": "2 + 2"}
        ))

    assert result.is_error
    assert result.content[0].text == "Gateway Error: Access denied to tool: math__calculate"
    assert opened_with == []  # brama nawet nie łączyła się z serwerem math

@pytest.mark.asyncio
async def test_tools_call_denied_hides_server_existence():
    """Klient bez uprawnień dostaje tę samą odpowiedź dla istniejącego i nieistniejącego serwera."""
    existing = await call_tool_handler(context_for(WEATHER_BOT), CallToolRequestParams(name="math__calculate", arguments={}))
    missing = await call_tool_handler(context_for(WEATHER_BOT), CallToolRequestParams(name="nope__tool", arguments={}))
    assert "Access denied" in existing.content[0].text
    assert "Access denied" in missing.content[0].text

@pytest.mark.asyncio
async def test_tools_call_allowed_with_permission():
    """Klient z uprawnieniem do serwera weather może wywołać jego narzędzie."""

    class MockSession:
        async def call_tool(self, name, arguments):
            return CallToolResult(content=[TextContent(type="text", text="Słonecznie")])

    with patch("gateway.router.session_pool", DirectSessions(fake_open_session(MockSession()))):
        result = await call_tool_handler(context_for(WEATHER_BOT), CallToolRequestParams(
            name="weather__get_weather", arguments={"city": "Kraków"}
        ))

    assert not result.is_error
    assert result.content[0].text == "Słonecznie"

@pytest.mark.asyncio
async def test_tools_call_without_client_is_unauthorized():
    result = await call_tool_handler(None, CallToolRequestParams(name="math__calculate", arguments={}))
    assert result.is_error
    assert result.content[0].text == "Gateway Error: Unauthorized"

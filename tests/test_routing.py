import pytest
from unittest.mock import patch
from mcp.types import Tool, CallToolRequestParams, PaginatedRequestParams
from gateway.router import list_tools_handler, call_tool_handler
from gateway.registry import registry
from gateway.config import ServerConfig

@pytest.fixture(autouse=True)
def setup_registry():
    """Przygotowuje rejestr serwerów przed każdym testem."""
    registry.add_server("weather", ServerConfig(url="http://mock-weather"))
    registry.add_server("math", ServerConfig(url="http://mock-math"))
    yield
    registry.remove_server("weather")
    registry.remove_server("math")

@pytest.mark.asyncio
async def test_tools_list_routing():
    """Testuje agregację narzędzi (z prefiksami) z wielu backendów."""
    
    async def mock_get_server_tools(server_name: str, url: str):
        if server_name == "weather":
            # Symulujemy, że po stronie bramy prefiksy są już dodane przez mockowaną funkcję
            # (get_server_tools w routerze samo dodaje prefiksy, więc mock musi je zwracać)
            return [Tool(name="weather__get_weather", description="Weather tool", inputSchema={"type": "object", "properties": {}})]
        elif server_name == "math":
            return [Tool(name="math__calculate", description="Math tool", inputSchema={"type": "object", "properties": {}})]
        return []

    with patch("gateway.router.get_server_tools", side_effect=mock_get_server_tools):
        response = await list_tools_handler(None, PaginatedRequestParams())
        
        tool_names = [t.name for t in response.tools]
        assert "weather__get_weather" in tool_names
        assert "math__calculate" in tool_names
        assert len(tool_names) == 2

@pytest.mark.asyncio
async def test_tools_call_routing():
    """Testuje routing wywołania pojedynczego narzędzia do właściwego backendu."""
    
    class MockClientSession:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def initialize(self): pass
        async def call_tool(self, name, arguments):
            # Upewniamy się, że prefiks został prawidłowo usunięty przed przekazaniem zapytania
            assert name == "calculate"
            assert arguments == {"expression": "2 + 2"}
            from mcp.types import CallToolResult, TextContent
            return CallToolResult(content=[TextContent(type="text", text="4")])

    class MockSseClient:
        async def __aenter__(self): return (None, None)
        async def __aexit__(self, *args): pass

    with patch("gateway.router.sse_client", return_value=MockSseClient()), \
         patch("gateway.router.ClientSession", return_value=MockClientSession()):
        
        result = await call_tool_handler(None, CallToolRequestParams(
            name="math__calculate", 
            arguments={"expression": "2 + 2"}
        ))
        
        assert len(result.content) == 1
        assert result.content[0].text == "4"

@pytest.mark.asyncio
async def test_tools_call_unknown_server():
    """Wywołanie narzędzia nieznanego serwera zwraca czytelny błąd (isError=True)."""
    result = await call_tool_handler(None, CallToolRequestParams(name="nope__tool", arguments={}))
    assert result.is_error
    assert "Server not found in registry: nope" in result.content[0].text

@pytest.mark.asyncio
async def test_tools_call_missing_prefix():
    """Nazwa narzędzia bez prefiksu serwera jest odrzucana."""
    result = await call_tool_handler(None, CallToolRequestParams(name="calculate", arguments={}))
    assert result.is_error
    assert "missing prefix" in result.content[0].text

@pytest.mark.asyncio
async def test_tools_call_hides_backend_error_details():
    """Szczegóły awarii backendu (np. wewnętrzny adres) nie trafiają do klienta."""

    class FailingSseClient:
        async def __aenter__(self):
            raise ConnectionError("connection refused: http://mock-math")
        async def __aexit__(self, *args): pass

    with patch("gateway.router.sse_client", return_value=FailingSseClient()):
        result = await call_tool_handler(None, CallToolRequestParams(name="math__calculate", arguments={}))

    assert result.is_error
    assert result.content[0].text == "Gateway Error: tool call failed"
    assert "mock-math" not in result.content[0].text

@pytest.mark.asyncio
async def test_get_server_tools_adds_prefix_and_keeps_fields():
    """get_server_tools dodaje prefiks serwera i nie gubi pól narzędzia (opis, schemat)."""
    from mcp.types import ListToolsResult
    from gateway.router import get_server_tools

    backend_tool = Tool(
        name="calculate",
        description="Math tool",
        inputSchema={"type": "object", "properties": {"expression": {"type": "string"}}},
    )

    class MockClientSession:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def initialize(self): pass
        async def list_tools(self): return ListToolsResult(tools=[backend_tool])

    class MockSseClient:
        async def __aenter__(self): return (None, None)
        async def __aexit__(self, *args): pass

    with patch("gateway.router.sse_client", return_value=MockSseClient()), \
         patch("gateway.router.ClientSession", return_value=MockClientSession()):
        tools = await get_server_tools("math", "http://mock-math")

    assert len(tools) == 1
    assert tools[0].name == "math__calculate"
    assert tools[0].description == "Math tool"
    assert tools[0].input_schema == backend_tool.input_schema

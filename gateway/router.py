import asyncio
import time
import traceback
from mcp.server.lowlevel.server import Server
from mcp.types import (
    TextContent,
    PaginatedRequestParams,
    CallToolRequestParams,
    ListToolsResult,
    CallToolResult,
)
from mcp.client.sse import sse_client
from mcp.client.session import ClientSession
from gateway.registry import registry
from gateway.metrics import metrics_registry

gateway_server = Server("MCP Gateway")

# Błąd, którego treść można bezpiecznie pokazać klientowi.
# Zawiera wyłącznie informacje podane przez samego klienta (np. nazwę narzędzia),
# a nie szczegóły wewnętrzne bramy (adresy backendów, treść wyjątków bibliotek).
class ToolRoutingError(Exception):
    pass

# Pobiera listę narzędzi z pojedynczego serwera podrzędnego i dodaje prefiks przestrzeni nazw.
# Dzięki temu unikamy kolizji nazw narzędzi pomiędzy różnymi serwerami backendowymi.
async def get_server_tools(server_name: str, url: str) -> list[Tool]:
    try:
        # Twardy timeout 5s - jeśli serwer nie odpowiada, pomijamy go, żeby nie blokować całego żądania
        async with asyncio.timeout(5.0):
            async with sse_client(url) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    response = await session.list_tools()
                    
                    # Prefiksujemy nazwę narzędzia: {serwer}__{nazwa_narzędzia}.
                    # Kopiujemy cały obiekt i zmieniamy tylko nazwę, dzięki czemu zachowane są
                    # wszystkie pola (opis, schematy wejścia/wyjścia, adnotacje) niezależnie od wersji SDK.
                    return [t.model_copy(update={"name": f"{server_name}__{t.name}"}) for t in response.tools]
    except TimeoutError:
        print(f"Warning: Timeout fetching tools from {server_name} at {url}")
        return []
    except Exception as e:
        # Izolacja awarii: błąd jednego backendu nie przerywa działania bramy
        print(f"Warning: Error fetching tools from {server_name}:")
        traceback.print_exc()
        return []

async def list_tools_handler(context, params: PaginatedRequestParams | dict | None) -> ListToolsResult:
    """Handler obsługujący zapytanie tools/list od klienta MCP. Odpytuje równolegle wszystkie serwery."""
    servers = registry.get_all_servers()
    
    # Odpytujemy wszystkie zarejestrowane serwery asynchronicznie i równolegle
    tasks = []
    for name, config in servers.items():
        tasks.append(get_server_tools(name, config.url))
        
    results = await asyncio.gather(*tasks)
    
    all_tools = []
    for tools in results:
        all_tools.extend(tools)
        
    return ListToolsResult(tools=all_tools)

async def call_tool_handler(context, params: CallToolRequestParams) -> CallToolResult:
    """Handler wywołania narzędzia tools/call.
    Parsuje prefiks, kieruje zapytanie do właściwego serwera i mierzy czas wykonania.
    """
    start_time = time.perf_counter()
    error = False
    
    try:
        name = params.name
        arguments = params.arguments or {}
        if "__" not in name:
            raise ToolRoutingError(f"Invalid tool name format (missing prefix): {name}")

        # Rozbijamy prefiks: np. 'math__calculate' -> server: 'math', tool: 'calculate'
        server_name, tool_name = name.split("__", 1)
        server_config = registry.get_server(server_name)

        if not server_config:
            raise ToolRoutingError(f"Server not found in registry: {server_name}")
            
        # Twardy limit 10s na realizację narzędzia w backendzie (ochrona przed zawieszeniem)
        async with asyncio.timeout(10.0):
            # Łączymy się z docelowym backendem i wywołujemy narzędzie z oryginalną (nieprefiksowaną) nazwą
            async with sse_client(server_config.url) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.call_tool(tool_name, arguments)
                    return result
    except Exception as e:
        error = True
        # Pełne szczegóły trafiają wyłącznie do logu bramy
        print(f"Error executing tool:")
        traceback.print_exc()
        # Klient dostaje tylko bezpieczny komunikat - bez adresów backendów i treści wyjątków
        if isinstance(e, ToolRoutingError):
            message = f"Gateway Error: {e}"
        elif isinstance(e, TimeoutError):
            message = "Gateway Error: tool call timed out"
        else:
            message = "Gateway Error: tool call failed"
        # Zgodnie ze specyfikacją MCP ustawiamy isError=True, aby klient wiedział o niepowodzeniu
        return CallToolResult(
            content=[TextContent(type="text", text=message)],
            isError=True
        )
    finally:
        # Zawsze rejestrujemy metrykę czasu odpowiedzi, nawet w przypadku wystąpienia błędu
        latency_ms = (time.perf_counter() - start_time) * 1000
        metrics_registry.record_call(latency_ms, error=error)

# Rejestrujemy handlery w lowlevel Server
# Dla ListToolsRequestParams uzywamy PaginatedRequestParams
gateway_server.add_request_handler("tools/list", PaginatedRequestParams, list_tools_handler)
gateway_server.add_request_handler("tools/call", CallToolRequestParams, call_tool_handler)

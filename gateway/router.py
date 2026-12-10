import asyncio
import time
import traceback
from mcp.server.lowlevel.server import Server
from mcp.types import (
    Tool,
    TextContent,
    PaginatedRequestParams,
    CallToolRequestParams,
    ListToolsResult,
    CallToolResult,
)
from gateway.config import ServerConfig
from mcp.shared.exceptions import MCPError
from gateway.rate_limit import rate_limiter
from gateway.registry import registry
from gateway.security import client_from_context
from gateway.transports import open_session
from gateway.metrics import metrics_registry

gateway_server = Server("MCP Gateway")

# Błąd, którego treść można bezpiecznie pokazać klientowi.
# Zawiera wyłącznie informacje podane przez samego klienta (np. nazwę narzędzia),
# a nie szczegóły wewnętrzne bramy (adresy backendów, treść wyjątków bibliotek).
class ToolRoutingError(Exception):
    pass

# Kod błędu JSON-RPC dla przekroczenia limitu żądań. Zakres -32000..-32099 jest zarezerwowany
# na błędy zdefiniowane przez implementację serwera; 29 nawiązuje do HTTP 429 Too Many Requests.
RATE_LIMITED = -32029

def rate_limit_message(retry_after: float) -> str:
    return f"Rate limit exceeded, retry in {retry_after:.1f} s"

# Pobiera listę narzędzi z pojedynczego serwera podrzędnego i dodaje prefiks przestrzeni nazw.
# Dzięki temu unikamy kolizji nazw narzędzi pomiędzy różnymi serwerami backendowymi.
async def get_server_tools(server_name: str, config: ServerConfig) -> list[Tool]:
    try:
        # Twardy timeout 5s - jeśli serwer nie odpowiada, pomijamy go, żeby nie blokować całego żądania
        async with asyncio.timeout(5.0):
            # open_session sam dobiera transport (sse / streamable_http / stdio) na podstawie konfiguracji
            async with open_session(config) as session:
                response = await session.list_tools()

                # Prefiksujemy nazwę narzędzia: {serwer}__{nazwa_narzędzia}.
                # Kopiujemy cały obiekt i zmieniamy tylko nazwę, dzięki czemu zachowane są
                # wszystkie pola (opis, schematy wejścia/wyjścia, adnotacje) niezależnie od wersji SDK.
                return [t.model_copy(update={"name": f"{server_name}__{t.name}"}) for t in response.tools]
    except TimeoutError:
        print(f"Warning: Timeout fetching tools from {server_name} ({config.transport})")
        return []
    except Exception:
        # Izolacja awarii: błąd jednego backendu nie przerywa działania bramy
        print(f"Warning: Error fetching tools from {server_name}:")
        traceback.print_exc()
        return []

async def list_tools_handler(context, params: PaginatedRequestParams | dict | None) -> ListToolsResult:
    """Handler obsługujący zapytanie tools/list od klienta MCP. Odpytuje równolegle wszystkie serwery.

    Klient dostaje wyłącznie narzędzia, do których ma uprawnienia - pozostałych w ogóle nie widzi.
    """
    client = client_from_context(context)
    if client is None:
        # Brak uwierzytelnionego klienta = brak dostępu (zasada "domyślnie odmawiaj")
        return ListToolsResult(tools=[])

    # Listowanie odpytuje wszystkie serwery, więc też podlega limitowi żądań klienta.
    # Odmowę zgłaszamy błędem protokołu - pusta lista sugerowałaby, że narzędzi po prostu nie ma.
    retry_after = rate_limiter.check(client.name, client.rate_limit)
    if retry_after:
        raise MCPError(code=RATE_LIMITED, message=rate_limit_message(retry_after))

    servers = registry.get_all_servers()
    
    # Odpytujemy wszystkie zarejestrowane serwery asynchronicznie i równolegle
    tasks = []
    for name, config in servers.items():
        tasks.append(get_server_tools(name, config))
        
    results = await asyncio.gather(*tasks)
    
    all_tools = []
    for tools in results:
        # Filtrowanie wg uprawnień klienta (Least Privilege): asystent nie widzi narzędzi,
        # których nie może użyć - zmniejsza to też liczbę narzędzi w kontekście modelu AI
        all_tools.extend(tool for tool in tools if client.can_use(tool.name))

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

        # Kontrola dostępu przed jakimkolwiek routingiem: klient bez uprawnień nie może
        # nawet sprawdzić, czy dany serwer istnieje. Filtrowanie listy narzędzi nie wystarcza,
        # bo klient może wywołać narzędzie po nazwie bez wcześniejszego tools/list.
        client = client_from_context(context)
        if client is None:
            raise ToolRoutingError("Unauthorized")

        # Limit żądań sprawdzamy przed uprawnieniami - wywołania odrzucone z braku uprawnień
        # też zużywają limit, więc nie da się masowo "sondować" nazw narzędzi
        retry_after = rate_limiter.check(client.name, client.rate_limit)
        if retry_after:
            raise ToolRoutingError(rate_limit_message(retry_after))

        if not client.can_use(name):
            raise ToolRoutingError(f"Access denied to tool: {name}")

        if "__" not in name:
            raise ToolRoutingError(f"Invalid tool name format (missing prefix): {name}")

        # Rozbijamy prefiks: np. 'math__calculate' -> server: 'math', tool: 'calculate'
        server_name, tool_name = name.split("__", 1)
        server_config = registry.get_server(server_name)

        if not server_config:
            raise ToolRoutingError(f"Server not found in registry: {server_name}")
            
        # Twardy limit 10s na realizację narzędzia w backendzie (ochrona przed zawieszeniem)
        async with asyncio.timeout(10.0):
            # Łączymy się z docelowym backendem (transport wg konfiguracji)
            # i wywołujemy narzędzie z oryginalną (nieprefiksowaną) nazwą
            async with open_session(server_config) as session:
                return await session.call_tool(tool_name, arguments)
    except Exception as e:
        error = True
        # Pełne szczegóły trafiają wyłącznie do logu bramy
        print("Error executing tool:")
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

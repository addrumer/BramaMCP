import asyncio
import logging
import time
from mcp.server.lowlevel.server import Server
from mcp.shared.exceptions import MCPError
from mcp.types import (
    Tool,
    TextContent,
    PaginatedRequestParams,
    CallToolRequestParams,
    ListToolsResult,
    CallToolResult,
)
from gateway.config import ServerConfig
from gateway.metrics import metrics_registry
from gateway.observability import log_event, mask_payload, new_request_id
from gateway.rate_limit import rate_limiter
from gateway.registry import registry
from gateway.security import client_from_context
from gateway.session_pool import session_pool

gateway_server = Server("MCP Gateway")

# Błąd, którego treść można bezpiecznie pokazać klientowi.
# Zawiera wyłącznie informacje podane przez samego klienta (np. nazwę narzędzia),
# a nie szczegóły wewnętrzne bramy (adresy backendów, treść wyjątków bibliotek).
# `status` to krótka kategoria wyniku zapisywana w logu (np. "denied", "rate_limited").
class ToolRoutingError(Exception):
    def __init__(self, message: str, status: str):
        super().__init__(message)
        self.status = status

# Kod błędu JSON-RPC dla przekroczenia limitu żądań. Zakres -32000..-32099 jest zarezerwowany
# na błędy zdefiniowane przez implementację serwera; 29 nawiązuje do HTTP 429 Too Many Requests.
RATE_LIMITED = -32029

def rate_limit_message(retry_after: float) -> str:
    return f"Rate limit exceeded, retry in {retry_after:.1f} s"

def elapsed_ms(start_time: float) -> float:
    return round((time.perf_counter() - start_time) * 1000, 2)

# Pobiera listę narzędzi z pojedynczego serwera podrzędnego i dodaje prefiks przestrzeni nazw.
# Dzięki temu unikamy kolizji nazw narzędzi pomiędzy różnymi serwerami backendowymi.
async def get_server_tools(server_name: str, config: ServerConfig) -> list[Tool]:
    try:
        # Twardy timeout 5s - jeśli serwer nie odpowiada, pomijamy go, żeby nie blokować całego żądania
        async with asyncio.timeout(5.0):
            # Sesja z puli (otwarta wcześniej albo nawiązywana teraz); transport dobierany wg konfiguracji
            async with session_pool.session(server_name, config) as session:
                response = await session.list_tools()

                # Prefiksujemy nazwę narzędzia: {serwer}__{nazwa_narzędzia}.
                # Kopiujemy cały obiekt i zmieniamy tylko nazwę, dzięki czemu zachowane są
                # wszystkie pola (opis, schematy wejścia/wyjścia, adnotacje) niezależnie od wersji SDK.
                return [t.model_copy(update={"name": f"{server_name}__{t.name}"}) for t in response.tools]
    except TimeoutError:
        log_event(logging.WARNING, "backend_unavailable", server=server_name, transport=config.transport,
                  reason="timeout")
        return []
    except Exception as e:
        # Izolacja awarii: błąd jednego backendu nie przerywa działania bramy
        log_event(logging.WARNING, "backend_unavailable", exc_info=True, server=server_name,
                  transport=config.transport, reason=f"{type(e).__name__}: {e}")
        return []

async def list_tools_handler(context, params: PaginatedRequestParams | dict | None) -> ListToolsResult:
    """Handler obsługujący zapytanie tools/list od klienta MCP. Odpytuje równolegle wszystkie serwery.

    Klient dostaje wyłącznie narzędzia, do których ma uprawnienia - pozostałych w ogóle nie widzi.
    """
    start_time = time.perf_counter()
    client = client_from_context(context)
    if client is None:
        # Brak uwierzytelnionego klienta = brak dostępu (zasada "domyślnie odmawiaj")
        log_event(logging.WARNING, "tools_list", client=None, status="unauthorized")
        return ListToolsResult(tools=[])

    # Listowanie odpytuje wszystkie serwery, więc też podlega limitowi żądań klienta.
    # Odmowę zgłaszamy błędem protokołu - pusta lista sugerowałaby, że narzędzi po prostu nie ma.
    retry_after = rate_limiter.check(client.name, client.rate_limit)
    if retry_after:
        log_event(logging.WARNING, "tools_list", client=client.name, status="rate_limited",
                  retry_after_s=round(retry_after, 1))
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

    log_event(logging.INFO, "tools_list", client=client.name, status="ok",
              tools=len(all_tools), latency_ms=elapsed_ms(start_time))
    return ListToolsResult(tools=all_tools)

async def call_tool_handler(context, params: CallToolRequestParams) -> CallToolResult:
    """Handler wywołania narzędzia tools/call.
    Parsuje prefiks, kieruje zapytanie do właściwego serwera i mierzy czas wykonania.
    Każde wywołanie (udane czy nie) kończy się jednym wpisem "tool_call" w logu bramy.
    """
    start_time = time.perf_counter()
    request_id = new_request_id()
    name = params.name
    arguments = params.arguments or {}
    client = client_from_context(context)
    server_name = name.split("__", 1)[0] if "__" in name else None

    # Wynik wywołania zapisywany w logu: "ok", "tool_error" (narzędzie zgłosiło błąd),
    # "unauthorized", "rate_limited", "denied", "invalid_name", "unknown_server", "timeout", "error"
    status = "error"
    unexpected_error = None  # nieoczekiwany wyjątek - do logu trafi jego pełny ślad stosu
    forwarded = False  # czy wywołanie przeszło kontrole bramy i zostało skierowane do serwera
    try:
        # Kontrola dostępu przed jakimkolwiek routingiem: klient bez uprawnień nie może
        # nawet sprawdzić, czy dany serwer istnieje. Filtrowanie listy narzędzi nie wystarcza,
        # bo klient może wywołać narzędzie po nazwie bez wcześniejszego tools/list.
        if client is None:
            raise ToolRoutingError("Unauthorized", status="unauthorized")

        # Limit żądań sprawdzamy przed uprawnieniami - wywołania odrzucone z braku uprawnień
        # też zużywają limit, więc nie da się masowo "sondować" nazw narzędzi
        retry_after = rate_limiter.check(client.name, client.rate_limit)
        if retry_after:
            raise ToolRoutingError(rate_limit_message(retry_after), status="rate_limited")

        if not client.can_use(name):
            raise ToolRoutingError(f"Access denied to tool: {name}", status="denied")

        if server_name is None:
            raise ToolRoutingError(f"Invalid tool name format (missing prefix): {name}", status="invalid_name")

        # Rozbijamy prefiks: np. 'math__calculate' -> server: 'math', tool: 'calculate'
        tool_name = name.split("__", 1)[1]
        server_config = registry.get_server(server_name)

        if not server_config:
            raise ToolRoutingError(f"Server not found in registry: {server_name}", status="unknown_server")

        forwarded = True
        # Twardy limit 10s na realizację narzędzia w backendzie (ochrona przed zawieszeniem)
        async with asyncio.timeout(10.0):
            # Wywołujemy narzędzie z oryginalną (nieprefiksowaną) nazwą przez sesję z puli -
            # bez ponownego łączenia się z serwerem i inicjalizacji sesji przy każdym wywołaniu
            async with session_pool.session(server_name, server_config) as session:
                result = await session.call_tool(tool_name, arguments)
        status = "tool_error" if result.is_error else "ok"
        return result
    except Exception as e:
        # Klient dostaje tylko bezpieczny komunikat - bez adresów backendów i treści wyjątków.
        # Pełne szczegóły trafiają wyłącznie do logu bramy, a request_id pozwala je tam odnaleźć.
        if isinstance(e, ToolRoutingError):
            status = e.status
            message = f"Gateway Error: {e}"
        elif isinstance(e, TimeoutError):
            status = "timeout"
            message = f"Gateway Error: tool call timed out (request_id={request_id})"
        else:
            status = "error"
            unexpected_error = e
            message = f"Gateway Error: tool call failed (request_id={request_id})"
        # Zgodnie ze specyfikacją MCP ustawiamy isError=True, aby klient wiedział o niepowodzeniu
        return CallToolResult(
            content=[TextContent(type="text", text=message)],
            isError=True
        )
    finally:
        latency_ms = elapsed_ms(start_time)
        # Metryki rejestrowane zawsze, także przy błędzie. Serwer i narzędzie podajemy tylko dla
        # wywołań skierowanych do serwera z rejestru - nazwy odrzuconych wywołań pochodzą od klienta
        metrics_registry.record_call(
            status, latency_ms,
            client=client.name if client else None,
            server=server_name if forwarded else None,
            tool=name if forwarded else None,
        )
        # Wpis w logu: kto, jakie narzędzie, z jakim wynikiem i w jakim czasie.
        # Argumenty są maskowane (hasła, tokeny, e-maile), a treść wyniku narzędzia nie jest zapisywana.
        if status in ("ok", "tool_error"):
            level = logging.INFO
        elif status in ("error", "timeout"):
            level = logging.ERROR
        else:
            level = logging.WARNING  # odmowy: brak uprawnień, limit, błędna nazwa
        log_event(
            level, "tool_call",
            exc_info=unexpected_error,
            request_id=request_id,
            client=client.name if client else None,
            tool=name,
            server=server_name,
            status=status,
            latency_ms=latency_ms,
            arguments=mask_payload(arguments),
            error=f"{type(unexpected_error).__name__}: {unexpected_error}" if unexpected_error else None,
        )

# Rejestrujemy handlery w lowlevel Server
# Dla ListToolsRequestParams uzywamy PaginatedRequestParams
gateway_server.add_request_handler("tools/list", PaginatedRequestParams, list_tools_handler)
gateway_server.add_request_handler("tools/call", CallToolRequestParams, call_tool_handler)

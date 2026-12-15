import asyncio
import logging
from contextlib import asynccontextmanager
import uvicorn
from fastapi import FastAPI, APIRouter, Security, Depends, HTTPException, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from starlette.responses import JSONResponse
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.sse import SseServerTransport
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import field_validator

from gateway.router import STREAMABLE_HTTP_PATH, gateway_server, tool_cache
from gateway.config import load_config, ServerConfig, validate_server_name
from gateway.registry import registry
from gateway.metrics import metrics_registry
from gateway.observability import log_event, setup_logging
from gateway.security import CLIENT_SCOPE_KEY, load_access_control
from gateway.session_pool import session_pool

# Konfiguracja i klucze wczytywane przy imporcie modułu - niepełna konfiguracja
# (brak klucza, brak klientów, powtórzony klucz) zatrzymuje start bramy
CONFIG = load_config()
ACCESS = load_access_control(CONFIG)
security = HTTPBearer()

def new_streamable_http_manager() -> StreamableHTTPSessionManager:
    """Obsługa transportu Streamable HTTP dla klientów bramy (endpoint /mcp).

    Tryb bezstanowy (stateless): brama nie przechowuje sesji klientów - każde żądanie HTTP jest
    obsługiwane niezależnie i samodzielnie uwierzytelniane kluczem z nagłówka. Dzięki temu dowolna
    instancja bramy może obsłużyć dowolne żądanie, więc kilka instancji można postawić za zwykłym
    load balancerem, bez przyklejania klienta do jednej instancji (sticky sessions).
    Odpowiedzi są zwykłym JSON-em (json_response), bez strumienia SSE - brama odpowiada na każde
    żądanie jednym komunikatem, więc strumieniowanie nie jest potrzebne.
    """
    return StreamableHTTPSessionManager(app=gateway_server, stateless=True, json_response=True)

# Asynchroniczny context manager cyklu życia aplikacji (standard FastAPI zastępujący on_event)
@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    registry.load_from_config(CONFIG.servers)
    log_event(
        logging.INFO, "gateway_started",
        servers={name: server.transport for name, server in CONFIG.servers.items()},
        clients=[client.name for client in ACCESS.clients],
    )
    # Menedżer Streamable HTTP można uruchomić tylko raz, więc przy każdym starcie aplikacji tworzymy nowy
    streamable_http = new_streamable_http_manager()
    try:
        async with streamable_http.run():
            app.state.streamable_http = streamable_http
            yield
    finally:
        app.state.streamable_http = None
        # Zamknięcie trwałych sesji z serwerami MCP (procesy serwerów stdio są kończone)
        await session_pool.close()

app = FastAPI(
    title="MCP Gateway",
    description="Brama agregująca dostęp do wielu serwerów narzędzi MCP",
    lifespan=lifespan
)

sse = SseServerTransport("/messages")

@app.get("/health")
async def health_check():
    """Podstawowy endpoint healthcheck zwracający status bramy i listę podłączonych serwerów."""
    return {"status": "ok", "service": "MCP Gateway", "servers": list(registry.get_all_servers().keys())}

def client_address(scope) -> str | None:
    """Adres IP, z którego przyszło żądanie (do logów bezpieczeństwa)."""
    client = scope.get("client")
    return client[0] if client else None

def verify_admin_key(request: Request, credentials: HTTPAuthorizationCredentials = Security(security)):
    """Weryfikacja Bearer tokena administratora dla endpointów zarządczych FastAPI."""
    if not ACCESS.is_admin(credentials.credentials):
        # Sam podany klucz nigdy nie trafia do logu
        log_event(logging.WARNING, "auth_failed", area="admin", path=request.url.path,
                  remote=client_address(request.scope))
        raise HTTPException(status_code=401, detail="Invalid API Key")
    return credentials.credentials

admin_router = APIRouter(prefix="/api/servers", dependencies=[Depends(verify_admin_key)])

class ServerRegistration(ServerConfig):
    """Treść żądania POST /api/servers: nazwa serwera i jego konfiguracja (jak w pliku YAML)."""
    name: str

    @field_validator("name")
    @classmethod
    def check_name(cls, name: str) -> str:
        return validate_server_name(name)

def mask_secrets(config: ServerConfig) -> dict:
    """Ukrywa wartości nagłówków i zmiennych środowiskowych (mogą zawierać tokeny do backendów)."""
    data = config.model_dump()
    data["headers"] = {key: "***" for key in config.headers}
    if config.env is not None:
        data["env"] = {key: "***" for key in config.env}
    return data

@admin_router.get("")
async def get_servers(check: bool = False):
    """Zwraca zarejestrowane serwery (bez wartości sekretów) wraz ze stanem połączenia z każdym.

    Domyślnie stan jest ostatnim znanym stanem z puli sesji (bez łączenia się z serwerami).
    Z parametrem ?check=true brama aktywnie sprawdza wszystkie serwery równolegle
    (nawiązuje sesję, jeśli trzeba, i wysyła ping MCP), co trwa najwyżej kilka sekund.
    """
    servers = dict(registry.get_all_servers())
    if check:
        statuses = await asyncio.gather(*(session_pool.check(name, config) for name, config in servers.items()))
    else:
        statuses = [session_pool.status(name) for name in servers]
    return {
        name: {**mask_secrets(config), "status": status}
        for (name, config), status in zip(servers.items(), statuses)
    }

@admin_router.post("")
async def add_server(registration: ServerRegistration):
    """Dynamicznie rejestruje nowy serwer w pamięci bez konieczności restartu bramy."""
    # Serwer stdio oznacza uruchomienie procesu na maszynie bramy. Przez API byłoby to
    # równoznaczne z wykonywaniem dowolnych komend, dlatego stdio jest dozwolone
    # wyłącznie w pliku konfiguracyjnym (wymaga dostępu do systemu plików bramy).
    if registration.transport == "stdio":
        raise HTTPException(
            status_code=400,
            detail="Serwery stdio można dodać wyłącznie w pliku konfiguracyjnym bramy.",
        )
    config = ServerConfig(**registration.model_dump(exclude={"name"}))
    previous = registry.get_server(registration.name)
    replaced = previous is not None
    registry.add_server(registration.name, config)
    if replaced and previous != config:
        # Sesja i lista narzędzi ze starej konfiguracji (np. innego adresu) nie będą już używane
        session_pool.remove(registration.name)
        tool_cache.discard(registration.name)
    # Zmiana konfiguracji w trakcie działania - wpis audytowy (bez nagłówków i zmiennych środowiskowych)
    log_event(logging.INFO, "server_added", server=registration.name, transport=config.transport,
              url=config.url, replaced=replaced)
    return {"message": f"Server {registration.name} added successfully."}

@admin_router.delete("/{name}")
async def remove_server(name: str):
    """Usuwa serwer z rejestru w trakcie działania bramy i zamyka sesję z nim.

    Narzędzia serwera znikają z tools/list, a ich wywołania kończą się błędem nieznanego serwera.
    Rejestr nie jest zapisywany, więc serwer z pliku konfiguracyjnego wróci po restarcie bramy.
    """
    if registry.get_server(name) is None:
        raise HTTPException(status_code=404, detail=f"Server not found: {name}")
    registry.remove_server(name)
    session_closed = session_pool.remove(name)
    tool_cache.discard(name)
    log_event(logging.INFO, "server_removed", server=name, session_closed=session_closed)
    return {"message": f"Server {name} removed."}

metrics_router = APIRouter(prefix="/api/metrics", dependencies=[Depends(verify_admin_key)])

@metrics_router.get("")
async def get_metrics():
    """Zwraca metryki wywołań narzędzi: łącznie oraz per klient, serwer i narzędzie
    (liczba wywołań, błędy według przyczyny, opóźnienia p50/p95/p99 z ostatnich wywołań)."""
    return metrics_registry.get_stats()

app.include_router(admin_router)
app.include_router(metrics_router)

# Middleware autoryzacyjny dla surowych aplikacji ASGI (/sse, /messages i /mcp).
# Ponieważ te endpointy są surowymi aplikacjami ASGI, nie przechodzą
# przez standardowy pipeline zależności FastAPI (Depends), więc autoryzację tokenem
# sprawdzamy bezpośrednio na poziomie nagłówków scope ASGI.
async def auth_middleware(scope, receive, send, app_endpoint):
    headers = dict(scope.get("headers", []))
    auth_header = headers.get(b"authorization", b"").decode("utf-8").strip()

    parts = auth_header.split(" ", 1)
    client = ACCESS.authenticate_client(parts[1]) if len(parts) == 2 and parts[0] == "Bearer" else None
    if client is None:
        # Sam podany klucz nigdy nie trafia do logu
        log_event(logging.WARNING, "auth_failed", area="mcp", path=scope.get("path"),
                  remote=client_address(scope))
        response = JSONResponse({"detail": "Unauthorized"}, status_code=401)
        await response(scope, receive, send)
        return

    # Dołączamy tożsamość klienta do żądania - handlery MCP (router.py) odczytują ją,
    # żeby filtrować listę narzędzi i sprawdzać uprawnienia przy każdym wywołaniu.
    scope[CLIENT_SCOPE_KEY] = client
    # Ustawienie scope["user"] powoduje, że SDK MCP wiąże sesję SSE z klientem, który ją otworzył:
    # inny klient nie może wysyłać wiadomości do cudzej sesji, nawet znając jej identyfikator.
    scope["user"] = AuthenticatedUser(AccessToken(token="", client_id=client.name, scopes=[]))
    await app_endpoint(scope, receive, send)

# Starlette przy app.mount("/sse", ...) ustawia w scope root_path="/sse".
# SseServerTransport łączy root_path z endpointem ("/messages"), przez co klient otrzymywał
# błędny adres POST (/sse/messages zamiast /messages). Czyszczenie root_path rozwiązuje ten problem.
async def sse_endpoint_auth(scope, receive, send):
    scope_copy = dict(scope)
    scope_copy["root_path"] = ""
    await auth_middleware(scope_copy, receive, send, sse_endpoint)

async def messages_endpoint_auth(scope, receive, send):
    scope_copy = dict(scope)
    scope_copy["root_path"] = ""
    await auth_middleware(scope_copy, receive, send, messages_endpoint)

async def sse_endpoint(scope, receive, send):
    async with sse.connect_sse(scope, receive, send) as (read_stream, write_stream):
        await gateway_server.run(read_stream, write_stream, gateway_server.create_initialization_options())

async def messages_endpoint(scope, receive, send):
    await sse.handle_post_message(scope, receive, send)

# Montujemy jako aplikacje ASGI - SseServerTransport wymaga bezpośredniej obsługi strumieni
app.mount("/sse", sse_endpoint_auth)
app.mount("/messages", messages_endpoint_auth)

async def streamable_http_endpoint(scope, receive, send):
    manager = getattr(app.state, "streamable_http", None)
    if manager is None:
        # Żądanie przed startem albo po zatrzymaniu aplikacji
        response = JSONResponse({"detail": "Gateway is not running"}, status_code=503)
        await response(scope, receive, send)
        return
    await manager.handle_request(scope, receive, send)

class StreamableHTTPRoute:
    """Endpoint /mcp jako surowa aplikacja ASGI z uwierzytelnieniem klienta.

    Obiekt (a nie funkcja) sprawia, że Starlette przekazuje mu żądanie bez opakowywania w Request.
    Używamy Route zamiast app.mount, bo mount przekierowuje "/mcp" na "/mcp/", a klienci
    Streamable HTTP nie podążają za przekierowaniami żądań POST.
    """
    async def __call__(self, scope, receive, send):
        await auth_middleware(scope, receive, send, streamable_http_endpoint)

app.add_route(STREAMABLE_HTTP_PATH, StreamableHTTPRoute(), methods=["GET", "POST", "DELETE"])

if __name__ == "__main__":
    uvicorn.run("gateway.main:app", host="0.0.0.0", port=8000, reload=False)

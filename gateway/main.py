from contextlib import asynccontextmanager
import uvicorn
from fastapi import FastAPI, APIRouter, Security, Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from starlette.responses import JSONResponse
from mcp.server.sse import SseServerTransport

from gateway.router import gateway_server
from gateway.config import load_config, ServerConfig
from gateway.registry import registry
from gateway.metrics import metrics_registry
from gateway.security import load_api_keys, keys_match

# Klucze wczytywane przy imporcie modułu - brak konfiguracji zatrzymuje start bramy
API_KEYS = load_api_keys()
security = HTTPBearer()

# Asynchroniczny context manager cyklu życia aplikacji (standard FastAPI zastępujący on_event)
@asynccontextmanager
async def lifespan(app: FastAPI):
    config = load_config()
    registry.load_from_config(config.servers)
    yield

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

def verify_admin_key(credentials: HTTPAuthorizationCredentials = Security(security)):
    """Weryfikacja Bearer tokena administratora dla endpointów zarządczych FastAPI."""
    if not keys_match(credentials.credentials, API_KEYS.admin_key):
        raise HTTPException(status_code=401, detail="Invalid API Key")
    return credentials.credentials

admin_router = APIRouter(prefix="/api/servers", dependencies=[Depends(verify_admin_key)])

@admin_router.get("")
async def get_servers():
    """Zwraca słownik wszystkich aktualnie zarejestrowanych serwerów."""
    return registry.get_all_servers()

@admin_router.post("")
async def add_server(name: str, url: str):
    """Dynamicznie rejestruje nowy serwer w pamięci bez konieczności restartu bramy."""
    registry.add_server(name, ServerConfig(url=url))
    return {"message": f"Server {name} added successfully."}

metrics_router = APIRouter(prefix="/api/metrics", dependencies=[Depends(verify_admin_key)])

@metrics_router.get("")
async def get_metrics():
    """Zwraca metryki wydajnościowe (opóźnienia p50/p95, liczbę zapytań i błędy)."""
    return metrics_registry.get_stats()

app.include_router(admin_router)
app.include_router(metrics_router)

# Middleware autoryzacyjny dla surowych aplikacji ASGI (/sse i /messages).
# Ponieważ te endpointy są montowane bezpośrednio przez app.mount(), nie przechodzą
# przez standardowy pipeline zależności FastAPI (Depends), więc autoryzację tokenem
# sprawdzamy bezpośrednio na poziomie nagłówków scope ASGI.
async def auth_middleware(scope, receive, send, app_endpoint):
    headers = dict(scope.get("headers", []))
    auth_header = headers.get(b"authorization", b"").decode("utf-8").strip()
    
    parts = auth_header.split(" ", 1)
    if len(parts) != 2 or parts[0] != "Bearer" or not keys_match(parts[1], API_KEYS.client_key):
        response = JSONResponse({"detail": "Unauthorized"}, status_code=401)
        await response(scope, receive, send)
        return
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

if __name__ == "__main__":
    uvicorn.run("gateway.main:app", host="0.0.0.0", port=8000, reload=False)

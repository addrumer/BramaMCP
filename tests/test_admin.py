import logging
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from gateway.config import ServerConfig
from gateway.main import app
from gateway.registry import registry
from tests.conftest import TEST_CLIENT_KEY, TEST_ADMIN_KEY

client = TestClient(app)

@pytest.fixture(autouse=True)
def setup_registry():
    """Zapewnia izolację testów poprzez czyszczenie rejestru serwerów przed i po teście."""
    # Czyszczenie rejestru serwerów przed wykonaniem testu
    servers = list(registry.get_all_servers().keys())
    for s in servers:
        registry.remove_server(s)
    yield
    # Przywrócenie czystego stanu rejestru po teście
    servers = list(registry.get_all_servers().keys())
    for s in servers:
        registry.remove_server(s)

def test_admin_unauthorized():
    """Weryfikuje blokowanie dostępu do API administracyjnego bez podania tokena Bearer."""
    response = client.get("/api/servers")
    assert response.status_code == 401

def test_admin_add_server():
    """Weryfikuje dynamiczne dodawanie serwera przez endpoint POST /api/servers."""
    headers = {"Authorization": f"Bearer {TEST_ADMIN_KEY}"}
    
    # Weryfikacja pustego rejestru przed dodaniem serwera
    response = client.get("/api/servers", headers=headers)
    assert response.status_code == 200
    assert response.json() == {}
    
    # Dodanie nowego serwera przez żądanie POST
    response = client.post("/api/servers", headers=headers, json={"name": "testserver", "url": "http://mock"})
    assert response.status_code == 200
    assert "successfully" in response.json()["message"]
    
    # Weryfikacja obecności nowo zarejestrowanego serwera
    response = client.get("/api/servers", headers=headers)
    assert response.status_code == 200
    servers = response.json()
    assert "testserver" in servers
    assert servers["testserver"]["url"] == "http://mock"

def test_admin_rejects_client_key():
    """Klucz klienta MCP (asystenta AI) nie może otwierać API administracyjnego."""
    response = client.get("/api/servers", headers={"Authorization": f"Bearer {TEST_CLIENT_KEY}"})
    assert response.status_code == 401

def test_admin_rejects_wrong_key():
    """Błędny klucz jest odrzucany przez API administracyjne."""
    response = client.get("/api/servers", headers={"Authorization": "Bearer wrong-key"})
    assert response.status_code == 401

def test_metrics_requires_admin_key():
    """Metryki są dostępne wyłącznie dla administratora."""
    assert client.get("/api/metrics", headers={"Authorization": f"Bearer {TEST_CLIENT_KEY}"}).status_code == 401
    assert client.get("/api/metrics", headers={"Authorization": f"Bearer {TEST_ADMIN_KEY}"}).status_code == 200

def test_sse_rejects_missing_key():
    """Połączenie MCP bez nagłówka Authorization jest odrzucane."""
    response = client.get("/sse")
    assert response.status_code == 401

def test_sse_rejects_admin_key():
    """Klucz administratora nie służy do łączenia się jako klient MCP."""
    response = client.get("/sse", headers={"Authorization": f"Bearer {TEST_ADMIN_KEY}"})
    assert response.status_code == 401

def test_messages_rejects_wrong_key():
    """Wysyłanie wiadomości MCP z błędnym kluczem jest odrzucane."""
    response = client.post("/messages?session_id=abc", headers={"Authorization": "Bearer wrong-key"}, json={})
    assert response.status_code == 401

ADMIN_HEADERS = {"Authorization": f"Bearer {TEST_ADMIN_KEY}"}

def test_admin_add_streamable_http_server():
    """Przez API można dodać serwer z innym transportem sieciowym - bez zmian w kodzie bramy."""
    response = client.post("/api/servers", headers=ADMIN_HEADERS, json={
        "name": "remote", "transport": "streamable_http", "url": "http://remote:9000/mcp",
    })
    assert response.status_code == 200
    assert registry.get_server("remote").transport == "streamable_http"

def test_admin_rejects_stdio_server():
    """Serwera stdio nie da się dodać przez API (oznaczałoby to uruchamianie dowolnych komend)."""
    response = client.post("/api/servers", headers=ADMIN_HEADERS, json={
        "name": "evil", "transport": "stdio", "command": "rm", "args": ["-rf", "/"],
    })
    assert response.status_code == 400
    assert registry.get_server("evil") is None

@pytest.mark.parametrize("payload", [
    {"name": "bad__name", "url": "http://mock"},
    {"name": "nourl", "transport": "streamable_http"},
    {"name": "typo", "url": "http://mock", "hedaers": {}},
])
def test_admin_rejects_invalid_server(payload):
    """Niepoprawna konfiguracja (nazwa z '__', brak url, nieznane pole) jest odrzucana z kodem 422."""
    response = client.post("/api/servers", headers=ADMIN_HEADERS, json=payload)
    assert response.status_code == 422
    assert registry.get_all_servers() == {}

def test_admin_masks_secrets():
    """Lista serwerów nie ujawnia wartości nagłówków (np. tokenów do backendów)."""
    client.post("/api/servers", headers=ADMIN_HEADERS, json={
        "name": "secured", "transport": "streamable_http", "url": "http://x/mcp",
        "headers": {"Authorization": "Bearer backend-secret"},
    })
    response = client.get("/api/servers", headers=ADMIN_HEADERS)
    assert response.json()["secured"]["headers"] == {"Authorization": "***"}
    assert "backend-secret" not in response.text


# --- Stan serwerów i usuwanie serwera w trakcie działania ---

ADMIN = {"Authorization": f"Bearer {TEST_ADMIN_KEY}"}


def test_admin_lists_server_status():
    """GET /api/servers podaje stan połączenia; nieużywany serwer nie ma jeszcze sesji."""
    registry.add_server("math", ServerConfig(transport="streamable_http", url="http://mock/mcp"))
    servers = client.get("/api/servers", headers=ADMIN).json()
    assert servers["math"]["status"] == {"state": "not_connected"}


def test_admin_check_servers_actively():
    """?check=true sprawdza wszystkie serwery przez pulę sesji (połączenie i ping)."""
    registry.add_server("math", ServerConfig(transport="streamable_http", url="http://mock/mcp"))
    registry.add_server("weather", ServerConfig(url="http://mock/sse"))

    async def fake_check(name, config):
        if name == "math":
            return {"state": "connected", "idle_s": 0.0}
        return {"state": "disconnected", "last_error": "connect failed: refused", "check_error": "refused"}

    pool = MagicMock()
    pool.check = fake_check
    with patch("gateway.main.session_pool", pool):
        servers = client.get("/api/servers?check=true", headers=ADMIN).json()
    assert servers["math"]["status"]["state"] == "connected"
    assert servers["weather"]["status"]["state"] == "disconnected"
    pool.status.assert_not_called()


def test_admin_remove_server(caplog):
    caplog.set_level(logging.INFO, logger="gateway")
    registry.add_server("math", ServerConfig(transport="streamable_http", url="http://mock/mcp"))
    pool = MagicMock()
    pool.remove.return_value = True
    with patch("gateway.main.session_pool", pool):
        response = client.delete("/api/servers/math", headers=ADMIN)

    assert response.status_code == 200
    assert registry.get_server("math") is None
    assert "math" not in client.get("/api/servers", headers=ADMIN).json()
    # Sesja z usuniętym serwerem jest zamykana, a zmiana trafia do logu audytowego
    pool.remove.assert_called_once_with("math")
    [record] = [r for r in caplog.records if r.getMessage() == "server_removed"]
    assert record.fields == {"server": "math", "session_closed": True}


def test_admin_remove_unknown_server():
    response = client.delete("/api/servers/nonexistent", headers=ADMIN)
    assert response.status_code == 404


def test_admin_remove_requires_admin_key():
    registry.add_server("math", ServerConfig(transport="streamable_http", url="http://mock/mcp"))
    response = client.delete("/api/servers/math", headers={"Authorization": f"Bearer {TEST_CLIENT_KEY}"})
    assert response.status_code == 401
    assert registry.get_server("math") is not None


def test_admin_replace_server_closes_old_session():
    """Zmiana konfiguracji serwera zamyka sesję otwartą ze starą konfiguracją; ta sama konfiguracja nie."""
    payload = {"name": "math", "transport": "streamable_http", "url": "http://mock/mcp"}
    pool = MagicMock()
    with patch("gateway.main.session_pool", pool):
        client.post("/api/servers", headers=ADMIN, json=payload)  # nowy serwer
        client.post("/api/servers", headers=ADMIN, json=payload)  # ta sama konfiguracja
        pool.remove.assert_not_called()
        client.post("/api/servers", headers=ADMIN, json={**payload, "url": "http://other/mcp"})
    pool.remove.assert_called_once_with("math")

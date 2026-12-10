import pytest
from fastapi.testclient import TestClient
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
    response = client.post("/api/servers?name=testserver&url=http://mock", headers=headers)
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

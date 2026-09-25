import pytest
from fastapi.testclient import TestClient
from gateway.main import app
from gateway.registry import registry
import os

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
    api_key = os.environ.get("GATEWAY_API_KEY", "dev-secret-key")
    headers = {"Authorization": f"Bearer {api_key}"}
    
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

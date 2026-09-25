from fastapi.testclient import TestClient
from gateway.main import app

client = TestClient(app)

def test_health_check():
    """Weryfikuje poprawność działania endpointu /health i strukturę odpowiedzi."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "MCP Gateway"
    assert "servers" in data

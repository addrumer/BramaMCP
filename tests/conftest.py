import os
from pathlib import Path
from types import SimpleNamespace

# Testowe klucze i konfiguracja ustawiane przed importem gateway.main
# (brama bez kluczy i bez klientów nie startuje). pytest wczytuje conftest.py
# przed modułami testów, więc wartości są gotowe na czas importu.
TEST_CLIENT_KEY = "test-client-key"
TEST_WEATHER_BOT_KEY = "test-weather-bot-key"
TEST_ADMIN_KEY = "test-admin-key"

os.environ["GATEWAY_API_KEY"] = TEST_CLIENT_KEY
os.environ["GATEWAY_WEATHER_BOT_KEY"] = TEST_WEATHER_BOT_KEY
os.environ["GATEWAY_ADMIN_KEY"] = TEST_ADMIN_KEY
os.environ["GATEWAY_CONFIG_PATH"] = str(Path(__file__).parent / "fixtures" / "gateway-test.yaml")

from gateway.security import CLIENT_SCOPE_KEY, Client  # noqa: E402 - import po ustawieniu zmiennych

# Klienci odpowiadający tests/fixtures/gateway-test.yaml
ASSISTANT = Client(name="assistant", key=TEST_CLIENT_KEY, allowed_tools=("*",))
WEATHER_BOT = Client(name="weather_bot", key=TEST_WEATHER_BOT_KEY, allowed_tools=("weather__*",))


def context_for(client):
    """Kontekst żądania MCP, jaki dostaje handler, gdy middleware uwierzytelnił danego klienta."""
    return SimpleNamespace(request=SimpleNamespace(scope={CLIENT_SCOPE_KEY: client}))

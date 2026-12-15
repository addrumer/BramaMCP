import os
from pathlib import Path
from types import SimpleNamespace

import pytest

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


class DirectSessions:
    """Atrapa puli sesji do testów routingu: każde żądanie dostaje sesję z podanej funkcji.

    Zastępuje gateway.router.session_pool, gdy test sprawdza logikę routera, a nie samą pulę
    (sesje nie są utrzymywane między wywołaniami). Pulę testuje tests/test_session_pool.py.
    """

    def __init__(self, opener):
        self.opener = opener

    def session(self, server_name, config):
        return self.opener(config)


@pytest.fixture(autouse=True)
def clear_tool_cache():
    """Listy narzędzi zapamiętane w jednym teście nie mogą wpływać na kolejne."""
    from gateway.router import tool_cache
    tool_cache.clear()
    yield
    tool_cache.clear()

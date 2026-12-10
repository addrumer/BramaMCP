import pytest
from gateway.config import GatewayConfig
from gateway.security import Client, client_from_context, keys_match, load_access_control
from tests.conftest import ASSISTANT, WEATHER_BOT, context_for


def make_config(**clients):
    """GatewayConfig z podanymi klientami, np. make_config(bot={"key_env": "BOT_KEY", "allowed_tools": ["*"]})."""
    return GatewayConfig(clients=clients)


@pytest.fixture
def env(monkeypatch):
    """Czyste zmienne środowiskowe z kluczem administratora i dwoma kluczami klientów."""
    monkeypatch.setenv("GATEWAY_ADMIN_KEY", "admin")
    monkeypatch.setenv("KEY_A", "key-a")
    monkeypatch.setenv("KEY_B", "key-b")
    return monkeypatch


def test_load_access_control(env):
    """Klucze klientów są czytane ze zmiennych wskazanych w konfiguracji."""
    access = load_access_control(make_config(
        a={"key_env": "KEY_A", "allowed_tools": ["*"]},
        b={"key_env": "KEY_B", "allowed_tools": ["weather__*"]},
    ))
    assert access.admin_key == "admin"
    assert [(c.name, c.key, c.allowed_tools) for c in access.clients] == [
        ("a", "key-a", ("*",)),
        ("b", "key-b", ("weather__*",)),
    ]


def test_missing_admin_key(env):
    env.delenv("GATEWAY_ADMIN_KEY")
    with pytest.raises(RuntimeError, match="GATEWAY_ADMIN_KEY"):
        load_access_control(make_config(a={"key_env": "KEY_A"}))


def test_missing_client_key(env):
    """Brak zmiennej z kluczem klienta zatrzymuje start (brak wartości domyślnej)."""
    with pytest.raises(RuntimeError, match="KEY_MISSING"):
        load_access_control(make_config(a={"key_env": "KEY_MISSING"}))


def test_no_clients(env):
    with pytest.raises(RuntimeError, match="Brak klientów"):
        load_access_control(make_config())


def test_duplicate_client_keys(env):
    """Dwóch klientów z tym samym kluczem byłoby nie do odróżnienia."""
    env.setenv("KEY_B", "key-a")
    with pytest.raises(RuntimeError, match="muszą być różne"):
        load_access_control(make_config(a={"key_env": "KEY_A"}, b={"key_env": "KEY_B"}))


def test_client_key_equal_to_admin_key(env):
    env.setenv("KEY_A", "admin")
    with pytest.raises(RuntimeError, match="muszą być różne"):
        load_access_control(make_config(a={"key_env": "KEY_A"}))


def test_authenticate_client(env):
    access = load_access_control(make_config(a={"key_env": "KEY_A"}, b={"key_env": "KEY_B"}))
    assert access.authenticate_client("key-b").name == "b"
    assert access.authenticate_client("wrong") is None
    assert access.authenticate_client("admin") is None
    assert access.is_admin("admin")
    assert not access.is_admin("key-a")


@pytest.mark.parametrize("tool, allowed", [
    ("weather__get_weather", True),
    ("weather__forecast", True),
    ("math__calculate", False),
    ("weatherX__get_weather", False),
])
def test_can_use_server_pattern(tool, allowed):
    """Wzorzec 'weather__*' obejmuje wszystkie narzędzia serwera weather i nic więcej."""
    assert WEATHER_BOT.can_use(tool) is allowed


def test_can_use_exact_and_wildcard():
    exact = Client(name="c", key="k", allowed_tools=("math__calculate",))
    assert exact.can_use("math__calculate")
    assert not exact.can_use("math__calculate_more")
    assert ASSISTANT.can_use("anything__at_all")


def test_no_patterns_means_no_access():
    """Klient bez wzorców nie ma dostępu do żadnego narzędzia (domyślnie odmawiaj)."""
    assert not Client(name="c", key="k", allowed_tools=()).can_use("weather__get_weather")


def test_client_repr_hides_key():
    """Klucz nie może wyciec do logów przez repr obiektu klienta."""
    assert "test-weather-bot-key" not in repr(WEATHER_BOT)


def test_client_from_context():
    assert client_from_context(context_for(WEATHER_BOT)) is WEATHER_BOT
    assert client_from_context(None) is None
    assert client_from_context(context_for("not-a-client")) is None


def test_keys_match():
    """Porównanie kluczy rozróżnia klucze poprawne i błędne."""
    assert keys_match("secret", "secret")
    assert not keys_match("secret", "secreT")
    assert not keys_match("", "secret")

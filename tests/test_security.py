import pytest
from gateway.security import load_api_keys, keys_match


def test_load_api_keys_reads_env(monkeypatch):
    """Klucze są wczytywane ze zmiennych środowiskowych."""
    monkeypatch.setenv("GATEWAY_API_KEY", "client")
    monkeypatch.setenv("GATEWAY_ADMIN_KEY", "admin")
    keys = load_api_keys()
    assert keys.client_key == "client"
    assert keys.admin_key == "admin"


@pytest.mark.parametrize("missing", ["GATEWAY_API_KEY", "GATEWAY_ADMIN_KEY"])
def test_load_api_keys_fails_without_key(monkeypatch, missing):
    """Brama odmawia startu, gdy brakuje któregokolwiek klucza (brak wartości domyślnej)."""
    monkeypatch.setenv("GATEWAY_API_KEY", "client")
    monkeypatch.setenv("GATEWAY_ADMIN_KEY", "admin")
    monkeypatch.delenv(missing)
    with pytest.raises(RuntimeError, match=missing):
        load_api_keys()


def test_load_api_keys_rejects_identical_keys(monkeypatch):
    """Klucz klienta i administratora muszą być różne."""
    monkeypatch.setenv("GATEWAY_API_KEY", "same")
    monkeypatch.setenv("GATEWAY_ADMIN_KEY", "same")
    with pytest.raises(RuntimeError, match="różne"):
        load_api_keys()


def test_keys_match():
    """Porównanie kluczy rozróżnia klucze poprawne i błędne."""
    assert keys_match("secret", "secret")
    assert not keys_match("secret", "secreT")
    assert not keys_match("", "secret")

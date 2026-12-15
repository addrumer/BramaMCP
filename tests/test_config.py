import pytest
from pydantic import ValidationError
from gateway.config import GatewayConfig, ServerConfig, load_config


def test_url_only_config_defaults_to_sse():
    """Stara konfiguracja z samym `url` nadal działa - domyślnym transportem jest SSE."""
    config = ServerConfig(url="http://localhost:8001/sse")
    assert config.transport == "sse"


def test_streamable_http_config():
    config = ServerConfig(transport="streamable_http", url="http://localhost:8002/mcp", headers={"Authorization": "Bearer x"})
    assert config.transport == "streamable_http"
    assert config.headers == {"Authorization": "Bearer x"}


def test_stdio_config():
    config = ServerConfig(transport="stdio", command="python", args=["-m", "server"])
    assert config.command == "python"
    assert config.args == ["-m", "server"]


@pytest.mark.parametrize("data, message", [
    ({"transport": "sse"}, "wymaga pola 'url'"),
    ({"transport": "streamable_http"}, "wymaga pola 'url'"),
    ({"transport": "stdio"}, "wymaga pola 'command'"),
    ({"transport": "stdio", "command": "python", "url": "http://x"}, "nie dotyczą transportu 'stdio'"),
    ({"transport": "sse", "url": "http://x", "command": "python"}, "tylko transportu 'stdio'"),
])
def test_invalid_transport_fields(data, message):
    """Każdy transport wymaga swoich pól i odrzuca pola innych transportów."""
    with pytest.raises(ValidationError, match=message):
        ServerConfig(**data)


def test_unknown_transport_rejected():
    with pytest.raises(ValidationError):
        ServerConfig(transport="websocket", url="ws://x")


def test_unknown_field_rejected():
    """Literówka w nazwie pola jest błędem, a nie cicho ignorowanym wpisem."""
    with pytest.raises(ValidationError):
        ServerConfig(transport="stdio", comand="python")


@pytest.mark.parametrize("name", ["weather", "math_local", "my-server", "srv2"])
def test_valid_server_names(name):
    GatewayConfig(servers={name: ServerConfig(url="http://x")})


@pytest.mark.parametrize("name", ["my__server", "_srv", "srv_", "with space", "", "zażółć"])
def test_invalid_server_names(name):
    """Nazwa serwera nie może zawierać separatora prefiksu '__' ani nietypowych znaków."""
    with pytest.raises(ValidationError, match="Niepoprawna nazwa serwera"):
        GatewayConfig(servers={name: ServerConfig(url="http://x")})


def test_protocol_mode():
    """Domyślnie brama uzgadnia najnowszą wspólną wersję protokołu; "legacy" wymusza initialize."""
    assert ServerConfig(url="http://x").protocol == "auto"
    assert ServerConfig(url="http://x", protocol="legacy").protocol == "legacy"
    with pytest.raises(ValidationError):
        ServerConfig(url="http://x", protocol="2024-11-05")


@pytest.mark.parametrize("path", ["config.yaml", "config-docker.yaml"])
def test_repository_configs_are_valid(monkeypatch, path):
    """Pliki konfiguracyjne z repozytorium przechodzą walidację i zawierają wszystkie trzy transporty."""
    monkeypatch.setenv("GATEWAY_CONFIG_PATH", path)
    config = load_config()
    transports = {server.transport for server in config.servers.values()}
    assert transports == {"sse", "streamable_http", "stdio"}


def test_repository_configs_define_least_privilege_clients(monkeypatch):
    """Konfiguracja demonstracyjna zawiera klienta z pełnym i klienta z ograniczonym dostępem."""
    for path in ("config.yaml", "config-docker.yaml"):
        monkeypatch.setenv("GATEWAY_CONFIG_PATH", path)
        clients = load_config().clients
        assert clients["assistant"].allowed_tools == ["*"]
        assert clients["weather_bot"].allowed_tools == ["weather__*"]


@pytest.mark.parametrize("clients", [
    {"bad name": {"key_env": "KEY"}},                                 # niedozwolone znaki w nazwie klienta
    {"bot": {"key_env": "not a var name"}},                          # niepoprawna nazwa zmiennej
    {"bot": {"key_env": "KEY", "allowed_tools": [""]}},              # pusty wzorzec
    {"bot": {"key": "plaintext-secret", "allowed_tools": ["*"]}},    # klucz wpisany wprost zamiast key_env
])
def test_invalid_client_configs(clients):
    with pytest.raises(ValidationError):
        GatewayConfig(clients=clients)


def test_unknown_top_level_section_rejected():
    """Literówka w nazwie sekcji (np. 'client' zamiast 'clients') jest błędem."""
    with pytest.raises(ValidationError):
        GatewayConfig(client={})

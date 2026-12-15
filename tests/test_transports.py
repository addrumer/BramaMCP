import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from unittest.mock import patch

import pytest
import pytest_asyncio
from mcp.types import CallToolRequestParams

from gateway.config import ServerConfig
from gateway.registry import registry
from gateway.router import call_tool_handler, get_server_tools
from gateway.session_pool import IDLE_CHECK_AFTER, SessionPool
from tests.conftest import ASSISTANT, context_for

# Testy integracyjne warstwy transportowej: prawdziwy serwer MCP (mock_servers/math_server)
# uruchamiany w każdym z trzech wariantów transportu, bez mockowania połączeń.

REPO_ROOT = Path(__file__).resolve().parent.parent
MATH_SERVER_ARGS = ["-m", "mock_servers.math_server.main"]


def free_port() -> int:
    """Zwraca wolny port TCP na localhost."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_port(port: int, timeout: float = 15.0):
    """Czeka, aż serwer zacznie przyjmować połączenia na podanym porcie."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"Serwer na porcie {port} nie wystartował w {timeout} s")


def start_math_server(transport: str, port: int) -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, *MATH_SERVER_ARGS, "--transport", transport, "--port", str(port)],
        cwd=REPO_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    wait_for_port(port)
    return process


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest_asyncio.fixture(autouse=True)
async def pool():
    """Osobna pula sesji na każdy test - sesje zamykane w pętli zdarzeń, w której je otwarto."""
    clock = FakeClock()
    pool = SessionPool(clock=clock)
    pool.clock = clock
    with patch("gateway.router.session_pool", pool):
        yield pool
    await pool.close()


async def calculate(expression: str) -> str:
    result = await call_tool_handler(
        context_for(ASSISTANT), CallToolRequestParams(name="math__calculate", arguments={"expression": expression})
    )
    return result.content[0].text


@pytest.fixture(scope="module")
def network_servers():
    """Uruchamia serwer matematyczny w trybach SSE i Streamable HTTP na czas testów modułu."""
    processes = []
    ports = {}
    try:
        for transport in ("sse", "streamable-http"):
            port = free_port()
            processes.append(subprocess.Popen(
                [sys.executable, *MATH_SERVER_ARGS, "--transport", transport, "--port", str(port)],
                cwd=REPO_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ))
            ports[transport] = port
        for port in ports.values():
            wait_for_port(port)
        yield ports
    finally:
        for process in processes:
            process.terminate()
            process.wait(timeout=10)


@pytest.fixture
def server_configs(network_servers):
    """Konfiguracje tego samego serwera dostępnego przez trzy różne transporty."""
    return {
        "sse": ServerConfig(transport="sse", url=f"http://127.0.0.1:{network_servers['sse']}/sse"),
        "streamable_http": ServerConfig(
            transport="streamable_http", url=f"http://127.0.0.1:{network_servers['streamable-http']}/mcp"
        ),
        # "python" = interpreter, którym uruchomiono bramę (tu: testy)
        "stdio": ServerConfig(
            transport="stdio", command="python", args=[*MATH_SERVER_ARGS, "--transport", "stdio"], cwd=str(REPO_ROOT)
        ),
    }


TRANSPORTS = ["sse", "streamable_http", "stdio"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_list_tools_over_transport(server_configs, transport):
    """Brama pobiera listę narzędzi przez każdy transport i dodaje prefiks serwera."""
    tools = await get_server_tools("math", server_configs[transport])
    assert [t.name for t in tools] == ["math__calculate"]
    assert "expression" in tools[0].input_schema["properties"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_call_tool_over_transport(server_configs, transport):
    """Pełna ścieżka tools/call przez router bramy działa dla każdego transportu."""
    registry.add_server("math", server_configs[transport])
    try:
        result = await call_tool_handler(
            context_for(ASSISTANT), CallToolRequestParams(name="math__calculate", arguments={"expression": "6 * 7"})
        )
    finally:
        registry.remove_server("math")

    assert not result.is_error
    assert result.content[0].text == "42"


@pytest.mark.asyncio
async def test_unreachable_server_is_skipped():
    """Niedostępny serwer (zamknięty port) daje pustą listę narzędzi zamiast błędu bramy."""
    config = ServerConfig(transport="streamable_http", url=f"http://127.0.0.1:{free_port()}/mcp")
    assert await get_server_tools("down", config) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_session_reused_over_transport(server_configs, transport, pool):
    """Kolejne wywołania przez bramę korzystają z jednej sesji z serwerem (dla stdio: z jednego procesu)."""
    registry.add_server("math", server_configs[transport])
    try:
        assert await calculate("1 + 1") == "2"
        first_session = pool._sessions["math"]
        assert await calculate("2 + 2") == "4"
        assert await calculate("3 + 3") == "6"
    finally:
        registry.remove_server("math")
    assert pool._sessions["math"] is first_session


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["auto", "legacy"])
async def test_recovers_after_server_restart(pool, protocol):
    """Restart serwera: brama łączy się z nowym procesem serwera.

    W wersji protokołu 2026-07-28 ("auto") każde żądanie jest samodzielne, więc restart serwera
    Streamable HTTP jest dla bramy niewidoczny. W starszych wersjach ("legacy") sesja istnieje po
    stronie serwera i ginie przy restarcie - brama musi to wykryć i połączyć się ponownie.
    """
    port = free_port()
    registry.add_server("math", ServerConfig(
        transport="streamable_http", url=f"http://127.0.0.1:{port}/mcp", protocol=protocol,
    ))
    server = start_math_server("streamable-http", port)
    try:
        assert await calculate("1 + 1") == "2"

        # Restart w czasie bezczynności: sprawdzenie przed użyciem (ping, a w 2026-07-28
        # server/discover) wykrywa martwą sesję - wywołanie się udaje
        server.terminate()
        server.wait(timeout=10)
        server = start_math_server("streamable-http", port)
        pool.clock.now += IDLE_CHECK_AFTER + 1
        assert await calculate("2 + 2") == "4"

        server.terminate()
        server.wait(timeout=10)
        server = start_math_server("streamable-http", port)
        if protocol == "legacy":
            # Restart w trakcie aktywnego używania: jedno wywołanie kończy się błędem (bez ponawiania,
            # bo nie wiadomo, czy narzędzie zostało wykonane), następne łączy się już z nowym serwerem
            assert (await calculate("3 + 3")).startswith("Gateway Error")
        else:
            assert await calculate("3 + 3") == "6"
        assert await calculate("4 + 4") == "8"
    finally:
        registry.remove_server("math")
        server.terminate()
        server.wait(timeout=10)


# --- Wersje protokołu MCP ---

LEGACY_SERVER_ARGS = ["-m", "mock_servers.legacy_server.main"]


def legacy_server_config(*extra_args: str) -> ServerConfig:
    """Serwer bez SDK, znający tylko wersję 2024-11-05 (mock_servers/legacy_server)."""
    return ServerConfig(transport="stdio", command="python", args=[*LEGACY_SERVER_ARGS, *extra_args],
                        cwd=str(REPO_ROOT))


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("protocol, expected_version", [("auto", "2026-07-28"), ("legacy", "2025-11-25")])
async def test_protocol_version_negotiated(server_configs, transport, protocol, expected_version, pool):
    """Brama uzgadnia z serwerem najnowszą wspólną wersję protokołu i pokazuje ją w statusie serwera."""
    config = server_configs[transport].model_copy(update={"protocol": protocol})
    registry.add_server("math", config)
    try:
        assert await calculate("2 + 3") == "5"
    finally:
        registry.remove_server("math")
    status = pool.status("math")
    assert status["protocol_version"] == expected_version
    assert status["server_info"]["name"] == "Math Server"


@pytest.mark.asyncio
async def test_idle_check_without_ping_method(server_configs, pool):
    """Wersja 2026-07-28 nie ma metody ping - sesja jest sprawdzana przez server/discover i zostaje w użyciu."""
    registry.add_server("math", server_configs["stdio"])
    try:
        assert await calculate("1 + 1") == "2"
        first_session = pool._sessions["math"]
        pool.clock.now += IDLE_CHECK_AFTER + 1
        assert await calculate("2 + 2") == "4"
        assert (await pool.check("math", server_configs["stdio"]))["state"] == "connected"
    finally:
        registry.remove_server("math")
    assert pool._sessions["math"] is first_session
    assert pool.status("math")["protocol_version"] == "2026-07-28"


@pytest.mark.asyncio
async def test_server_without_sdk_on_oldest_protocol(pool):
    """Serwer innej implementacji (bez SDK), znający tylko 2024-11-05, działa przez bramę jak każdy inny."""
    config = legacy_server_config()
    registry.add_server("legacy", config)
    try:
        tools = await get_server_tools("legacy", config)
        assert [t.name for t in tools] == ["legacy__echo"]
        result = await call_tool_handler(
            context_for(ASSISTANT), CallToolRequestParams(name="legacy__echo", arguments={"text": "dzień dobry"})
        )
        assert not result.is_error
        assert result.content[0].text == "dzień dobry"

        status = pool.status("legacy")
        assert status["protocol_version"] == "2024-11-05"
        assert status["server_info"] == {"name": "Legacy Echo Server", "version": "0.1.0"}
        # W starszej wersji sprawdzenie bezczynnej sesji odbywa się zwykłym pingiem
        assert (await pool.check("legacy", config))["state"] == "connected"
    finally:
        registry.remove_server("legacy")


@pytest.mark.asyncio
async def test_unsupported_protocol_version_rejected(pool):
    """Serwer zgłaszający nieznaną wersję protokołu jest odrzucany z czytelną przyczyną w statusie."""
    config = legacy_server_config("--protocol-version", "2023-01-01")
    registry.add_server("legacy", config)
    try:
        result = await call_tool_handler(
            context_for(ASSISTANT), CallToolRequestParams(name="legacy__echo", arguments={"text": "x"})
        )
    finally:
        registry.remove_server("legacy")
    assert result.is_error
    status = pool.status("legacy")
    assert status["state"] == "disconnected"
    assert "Unsupported protocol version" in status["last_error"]


# --- Izolacja serwerów stdio ---

ENV_SERVER = str(REPO_ROOT / "tests" / "fixtures" / "env_server.py")
GATEWAY_SECRETS = ["GATEWAY_ADMIN_KEY", "GATEWAY_API_KEY", "GATEWAY_WEATHER_BOT_KEY", "GATEWAY_CONFIG_PATH"]


@pytest.mark.asyncio
async def test_stdio_server_does_not_see_gateway_secrets(pool, monkeypatch):
    """Serwer stdio nie dziedziczy środowiska bramy: dostaje tylko bezpieczne zmienne systemowe (np. PATH)
    i zmienne z pola `env` swojej konfiguracji, a nie klucze API bramy ani inne jej zmienne."""
    monkeypatch.setenv("GATEWAY_OTHER_SECRET", "nie-dla-serwerow")
    assert all(name in os.environ for name in GATEWAY_SECRETS)  # ustawione w procesie bramy (conftest)

    config = ServerConfig(transport="stdio", command="python", args=[ENV_SERVER], env={"ENV_SERVER_SETTING": "1"})
    registry.add_server("envsrv", config)
    try:
        result = await call_tool_handler(
            context_for(ASSISTANT), CallToolRequestParams(name="envsrv__env_names", arguments={})
        )
    finally:
        registry.remove_server("envsrv")

    assert not result.is_error
    names = set(result.content[0].text.splitlines())
    assert "ENV_SERVER_SETTING" in names
    assert "PATH" in names
    assert not names & {*GATEWAY_SECRETS, "GATEWAY_OTHER_SECRET"}

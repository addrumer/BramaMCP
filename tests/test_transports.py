import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from mcp.types import CallToolRequestParams

from gateway.config import ServerConfig
from gateway.registry import registry
from gateway.router import call_tool_handler, get_server_tools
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

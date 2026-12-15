import asyncio
from contextlib import asynccontextmanager
from unittest.mock import patch

import anyio
import pytest
import pytest_asyncio
from mcp.shared.exceptions import MCPError
from mcp.types import (CONNECTION_CLOSED, INVALID_PARAMS, INVALID_REQUEST, CallToolRequestParams, CallToolResult,
                       Implementation, TextContent)

from gateway.config import ServerConfig
from gateway.registry import registry
from gateway.router import call_tool_handler
from gateway.session_pool import BackendConnectionError, IDLE_CHECK_AFTER, SessionPool
from tests.conftest import ASSISTANT, WEATHER_BOT, context_for

CONFIG = ServerConfig(transport="streamable_http", url="http://mock/mcp")


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# Wersja protokołu i implementacja, którymi "przedstawia się" atrapa serwera
SESSION_INFO = {"protocol_version": "2025-11-25", "server_info": {"name": "Fake Server", "version": "1.0"}}


class FakeSession:
    protocol_version = "2025-11-25"
    server_info = Implementation(name="Fake Server", version="1.0")

    def __init__(self, number: int):
        self.number = number
        self.pings = 0
        self.ping_error = None

    async def send_ping(self):
        self.pings += 1
        if self.ping_error:
            raise self.ping_error

    async def call_tool(self, name, arguments):
        return CallToolResult(content=[TextContent(type="text", text=f"session {self.number}")])


class FakeBackend:
    """Atrapa transportu: liczy otwarte i zamknięte sesje, pozwala zasymulować awarie."""

    def __init__(self):
        self.opened: list[FakeSession] = []
        self.closed: list[FakeSession] = []
        self.connect_error = None
        self.connect_delay = 0.0
        self.crash = None  # anyio.Event - ustawienie symuluje awarię połączenia w tle

    @asynccontextmanager
    async def open(self, config):
        await asyncio.sleep(self.connect_delay)
        if self.connect_error:
            raise self.connect_error
        session = FakeSession(len(self.opened) + 1)
        self.opened.append(session)
        crash = self.crash = anyio.Event()

        async def watch_connection():
            # Jak w prawdziwych transportach: błąd zadania w tle zamyka całe połączenie
            await crash.wait()
            raise ConnectionResetError("backend crashed")

        try:
            async with anyio.create_task_group() as tg:
                tg.start_soon(watch_connection)
                try:
                    yield session
                finally:
                    tg.cancel_scope.cancel()
        finally:
            self.closed.append(session)


@pytest.fixture
def backend():
    return FakeBackend()


@pytest_asyncio.fixture
async def pool(backend):
    clock = FakeClock()
    pool = SessionPool(opener=backend.open, clock=clock)
    pool.clock = clock
    yield pool
    await pool.close()


async def use(pool, config=CONFIG, name="math"):
    async with pool.session(name, config) as session:
        return session


@pytest.mark.asyncio
async def test_session_reused_between_requests(pool, backend):
    """Kolejne żądania korzystają z tej samej sesji - połączenie otwierane jest tylko raz."""
    sessions = [await use(pool) for _ in range(5)]
    assert len(backend.opened) == 1
    assert all(s is sessions[0] for s in sessions)


@pytest.mark.asyncio
async def test_concurrent_first_requests_open_one_session(pool, backend):
    backend.connect_delay = 0.05
    sessions = await asyncio.gather(*(use(pool) for _ in range(10)))
    assert len(backend.opened) == 1
    assert len({id(s) for s in sessions}) == 1


@pytest.mark.asyncio
async def test_separate_session_per_server(pool, backend):
    await use(pool, name="math")
    await use(pool, name="weather")
    await use(pool, name="math")
    assert len(backend.opened) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    MCPError(code=CONNECTION_CLOSED, message="Connection closed"),
    MCPError(code=INVALID_REQUEST, message="Session not found"),  # Streamable HTTP po restarcie serwera
    MCPError(code=INVALID_REQUEST, message="Session terminated"),  # j.w., odpowiedź 404 bez treści błędu
    ConnectionResetError("reset"),
])
async def test_connection_error_drops_session(pool, backend, error):
    """Po błędzie połączenia sesja jest odrzucana, a następne żądanie otwiera nową."""
    with pytest.raises(type(error)):
        async with pool.session("math", CONFIG):
            raise error

    session = await use(pool)
    assert len(backend.opened) == 2
    assert session.number == 2
    await asyncio.sleep(0)  # zamykanie starej sesji odbywa się w tle
    assert backend.opened[0] in backend.closed


@pytest.mark.asyncio
async def test_request_error_keeps_session(pool, backend):
    """Błąd w samym żądaniu (np. złe argumenty) nie zrywa sesji używanej też przez innych klientów."""
    with pytest.raises(MCPError):
        async with pool.session("math", CONFIG):
            raise MCPError(code=INVALID_PARAMS, message="Unknown tool")
    await use(pool)
    assert len(backend.opened) == 1


@pytest.mark.asyncio
async def test_timeout_keeps_session(pool, backend):
    """Przekroczenie czasu przez jedno żądanie nie zamyka sesji pozostałym."""
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.01):
            async with pool.session("math", CONFIG):
                await asyncio.sleep(1)
    await use(pool)
    assert len(backend.opened) == 1


@pytest.mark.asyncio
async def test_connect_failure_reported_and_retried(pool, backend):
    """Nieudane połączenie zgłasza błąd, a kolejne żądanie próbuje połączyć się ponownie."""
    backend.connect_error = ConnectionRefusedError("connection refused")
    with pytest.raises(BackendConnectionError, match="ConnectionRefusedError: connection refused"):
        await use(pool)

    backend.connect_error = None
    session = await use(pool)
    assert session.number == 1


@pytest.mark.asyncio
async def test_connect_timeout(pool, backend):
    backend.connect_delay = 1.0
    with patch("gateway.session_pool.CONNECT_TIMEOUT", 0.05):
        with pytest.raises(BackendConnectionError, match="TimeoutError"):
            await use(pool)


@pytest.mark.asyncio
async def test_crashed_connection_replaced(pool, backend):
    """Awaria połączenia w tle (np. koniec procesu stdio) - następne żądanie dostaje nową sesję."""
    await use(pool)
    backend.crash.set()
    for _ in range(10):
        await asyncio.sleep(0)
    session = await use(pool)
    assert session.number == 2


@pytest.mark.asyncio
async def test_idle_session_checked_with_ping(pool, backend):
    """Długo nieużywana sesja jest sprawdzana pingiem; działająca zostaje w użyciu."""
    first = await use(pool)
    await use(pool)
    assert first.pings == 0  # aktywnie używana sesja nie jest pingowana

    pool.clock.now += IDLE_CHECK_AFTER + 1
    assert await use(pool) is first
    assert first.pings == 1
    assert len(backend.opened) == 1


@pytest.mark.asyncio
async def test_idle_session_replaced_when_ping_fails(pool, backend):
    """Restart serwera w czasie bezczynności: ping wykrywa martwą sesję i pula łączy się od nowa."""
    first = await use(pool)
    first.ping_error = MCPError(code=CONNECTION_CLOSED, message="Connection closed")
    pool.clock.now += IDLE_CHECK_AFTER + 1

    session = await use(pool)
    assert session.number == 2


@pytest.mark.asyncio
async def test_config_change_opens_new_session(pool, backend):
    """Zmiana konfiguracji serwera (np. przez API administracyjne) - pula łączy się według nowej."""
    await use(pool, CONFIG)
    session = await use(pool, ServerConfig(transport="streamable_http", url="http://other/mcp"))
    assert session.number == 2
    await asyncio.sleep(0)
    assert backend.opened[0] in backend.closed


@pytest.mark.asyncio
async def test_close_closes_all_sessions(pool, backend):
    await use(pool, name="math")
    await use(pool, name="weather")
    await pool.close()
    assert sorted(s.number for s in backend.closed) == [1, 2]


@pytest.mark.asyncio
async def test_router_shares_backend_session_between_clients(pool, backend):
    """Wywołania różnych klientów do tego samego serwera idą jedną sesją z puli."""
    registry.add_server("weather", CONFIG)
    try:
        with patch("gateway.router.session_pool", pool):
            for client in (ASSISTANT, WEATHER_BOT, ASSISTANT):
                result = await call_tool_handler(
                    context_for(client), CallToolRequestParams(name="weather__get_weather", arguments={}))
                assert result.content[0].text == "session 1"
    finally:
        registry.remove_server("weather")
    assert len(backend.opened) == 1


# --- Stan połączenia, aktywne sprawdzenie i usuwanie serwera (GET/DELETE /api/servers) ---

@pytest.mark.asyncio
async def test_status_of_unused_and_connected_server(pool):
    assert pool.status("math") == {"state": "not_connected"}
    await use(pool)
    assert pool.status("math") == {"state": "connected", "idle_s": 0.0, **SESSION_INFO}
    pool.clock.now += 12.5
    assert pool.status("math") == {"state": "connected", "idle_s": 12.5, **SESSION_INFO}


@pytest.mark.asyncio
async def test_status_while_connecting(pool, backend):
    backend.connect_delay = 0.05
    request = asyncio.create_task(use(pool))
    await asyncio.sleep(0)
    assert pool.status("math") == {"state": "connecting"}
    await request


@pytest.mark.asyncio
async def test_status_after_failed_connect_and_recovery(pool, backend):
    backend.connect_error = ConnectionRefusedError("refused")
    with pytest.raises(BackendConnectionError):
        await use(pool)
    status = pool.status("math")
    assert status["state"] == "disconnected"
    assert "connect failed" in status["last_error"] and "refused" in status["last_error"]

    backend.connect_error = None
    await use(pool)
    assert pool.status("math")["state"] == "connected"


@pytest.mark.asyncio
async def test_status_after_crash_in_background(pool, backend):
    """Awaria połączenia w tle jest widoczna w statusie, zanim kolejne żądanie odrzuci sesję."""
    await use(pool)
    backend.crash.set()
    for _ in range(10):
        await asyncio.sleep(0)
    status = pool.status("math")
    assert status["state"] == "disconnected"
    assert "backend crashed" in status["last_error"]


@pytest.mark.asyncio
async def test_check_connects_and_pings(pool, backend):
    assert await pool.check("math", CONFIG) == {"state": "connected", "idle_s": 0.0, **SESSION_INFO}
    assert len(backend.opened) == 1
    assert backend.opened[0].pings == 1
    # Sesja zostaje w puli dla kolejnych żądań
    await use(pool)
    assert len(backend.opened) == 1


@pytest.mark.asyncio
async def test_check_reports_unreachable_server(pool, backend):
    backend.connect_error = ConnectionRefusedError("refused")
    status = await pool.check("math", CONFIG)
    assert status["state"] == "disconnected"
    assert "refused" in status["check_error"]


@pytest.mark.asyncio
async def test_check_reports_failed_ping(pool, backend):
    await use(pool)
    backend.opened[0].ping_error = ConnectionResetError("gone")
    status = await pool.check("math", CONFIG)
    assert status["state"] == "disconnected"
    assert "gone" in status["last_error"]


@pytest.mark.asyncio
async def test_check_times_out(pool, backend):
    backend.connect_delay = 1.0
    status = await pool.check("math", CONFIG, timeout=0.01)
    assert status == {"state": "connecting", "check_error": "TimeoutError"}


@pytest.mark.asyncio
async def test_remove_closes_session(pool, backend):
    await use(pool)
    assert pool.remove("math") is True
    for _ in range(10):  # zamykanie odbywa się w tle
        await asyncio.sleep(0)
    assert backend.closed == backend.opened
    assert pool.status("math") == {"state": "not_connected"}
    assert pool.remove("math") is False
    # Ponowne dodanie serwera otwiera nową sesję
    await use(pool)
    assert len(backend.opened) == 2


@pytest.mark.asyncio
async def test_remove_clears_last_error(pool, backend):
    backend.connect_error = ConnectionRefusedError("refused")
    with pytest.raises(BackendConnectionError):
        await use(pool)
    assert pool.remove("math") is False
    assert pool.status("math") == {"state": "not_connected"}

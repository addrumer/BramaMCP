"""Pula trwałych sesji MCP z serwerami podrzędnymi.

Bez puli każde wywołanie przez bramę otwierało nowe połączenie z serwerem: nawiązanie połączenia,
inicjalizacja sesji MCP (initialize + notifications/initialized) i dopiero potem właściwe żądanie.
Dla serwera stdio oznaczało to dodatkowo uruchomienie nowego procesu przy każdym wywołaniu.
Pula utrzymuje jedną otwartą sesję na serwer i współdzieli ją między wszystkimi wywołaniami.

Dlaczego jedna wspólna sesja wystarcza i jest bezpieczna:
- protokół MCP (JSON-RPC) dopasowuje odpowiedzi do żądań po identyfikatorze, więc przez jedną
  sesję może jednocześnie płynąć wiele żądań różnych klientów,
- sesja z serwerem nie niesie tożsamości klienta bramy - uwierzytelnienie, uprawnienia i limity
  sprawdza brama przed wywołaniem, więc wspólna sesja nie miesza uprawnień klientów.

Każda sesja żyje we własnym zadaniu asyncio ("właściciel sesji"), bo transporty SDK MCP używają
grup zadań anyio, które muszą być otwierane i zamykane w tym samym zadaniu.

Obsługa awarii:
- połączenie jest nawiązywane leniwie, przy pierwszym użyciu (brama startuje, nawet gdy serwer
  jeszcze nie działa),
- sesja uznana za zerwaną jest odrzucana, a następne wywołanie otwiera nową,
- sesja nieużywana dłużej niż IDLE_CHECK_AFTER jest przed użyciem sprawdzana pingiem MCP
  (w wersji protokołu 2026-07-28, bez metody ping, zapytaniem server/discover),
  więc restart serwera w czasie bezczynności nie kończy się błędem pierwszego wywołania,
- wywołanie narzędzia NIE jest ponawiane automatycznie: gdy połączenie zerwie się w trakcie,
  nie wiadomo, czy narzędzie zostało wykonane, a ponowienie mogłoby wykonać je drugi raz
  (semantyka "co najwyżej raz"),
- zmiana konfiguracji serwera (np. przez API administracyjne) otwiera nową sesję.

Pula zna też stan połączenia z każdym serwerem (status) i umie go sprawdzić na żądanie (check):
z tego korzysta GET /api/servers. Usunięcie serwera z rejestru zamyka jego sesję (remove).
"""
import asyncio
import logging
import time
from contextlib import AsyncExitStack, asynccontextmanager
from typing import AsyncContextManager, AsyncIterator, Callable, Dict, Optional, Set

from mcp.client.session import ClientSession
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED

from gateway.config import ServerConfig
from gateway.observability import log_event
from gateway.transports import describe_session, open_session, ping

# Maksymalny czas nawiązania połączenia i inicjalizacji sesji [s]
CONNECT_TIMEOUT = 10.0
# Sesja nieużywana dłużej niż tyle sekund jest przed użyciem sprawdzana pingiem
IDLE_CHECK_AFTER = 30.0
PING_TIMEOUT = 2.0
# Maksymalny czas aktywnego sprawdzenia serwera (połączenie, jeśli trzeba, i ping) [s]
CHECK_TIMEOUT = 5.0

Opener = Callable[[ServerConfig], AsyncContextManager[ClientSession]]


class BackendConnectionError(Exception):
    """Nie udało się nawiązać sesji z serwerem MCP."""


def describe_error(error: Optional[BaseException]) -> str:
    """Krótki opis błędu do logu (rozpakowuje pojedyncze błędy z grup zadań anyio)."""
    while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    if error is None:
        return "session closed"
    text = str(error)
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


# Komunikaty, którymi serwer Streamable HTTP zgłasza nieznaną sesję (np. po restarcie serwera
# odpowiada HTTP 404). "Session not found" wysyłają serwery SDK MCP (Python, TypeScript),
# a "Session terminated" to komunikat klienta SDK, gdy odpowiedź 404 nie zawiera treści błędu.
SESSION_LOST_MESSAGES = ("session not found", "session terminated")


def is_connection_error(error: BaseException) -> bool:
    """Czy błąd oznacza zerwane połączenie, a nie np. błąd w samym żądaniu?

    MCPError to odpowiedź na poziomie protokołu, czyli połączenie działa - chyba że SDK zgłasza
    jego zamknięcie (CONNECTION_CLOSED) albo serwer nie zna już sesji (SESSION_LOST_MESSAGES).
    Każdy inny wyjątek oznacza nieznany stan połączenia, więc bezpieczniej takiej sesji nie używać.
    """
    if isinstance(error, MCPError):
        message = error.error.message.lower()
        return error.error.code == CONNECTION_CLOSED or any(m in message for m in SESSION_LOST_MESSAGES)
    return True


class _PooledSession:
    """Jedna trwała sesja z serwerem, utrzymywana przez osobne zadanie-właściciela."""

    def __init__(self, server_name: str, config: ServerConfig, opener: Opener, now: float):
        self.server_name = server_name
        self.config = config
        self.last_used = now
        self.closed = False
        self._session: Optional[ClientSession] = None
        self._error: Optional[BaseException] = None
        self._opener = opener
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self.task = asyncio.create_task(self._run(), name=f"mcp-session:{server_name}")

    @property
    def ready(self) -> bool:
        """Czy próba połączenia już się zakończyła (sukcesem albo błędem)."""
        return self._ready.is_set()

    @property
    def error(self) -> Optional[BaseException]:
        return self._error

    @property
    def session(self) -> Optional[ClientSession]:
        return self._session

    async def _run(self):
        start = time.perf_counter()
        connected = False
        try:
            async with AsyncExitStack() as stack:
                async with asyncio.timeout(CONNECT_TIMEOUT):
                    self._session = await stack.enter_async_context(self._opener(self.config))
                connected = True
                log_event(logging.INFO, "backend_connected", server=self.server_name,
                          transport=self.config.transport, **describe_session(self._session),
                          latency_ms=round((time.perf_counter() - start) * 1000, 2))
                self._ready.set()
                # Sesja pozostaje otwarta do czasu zamknięcia przez pulę albo awarii transportu
                await self._stop.wait()
        except Exception as e:
            self._error = e
            if connected:
                log_event(logging.WARNING, "backend_disconnected", server=self.server_name,
                          transport=self.config.transport, reason=describe_error(e))
        finally:
            self.closed = True
            self._ready.set()

    async def wait_ready(self) -> ClientSession:
        """Czeka na nawiązanie sesji; zgłasza BackendConnectionError, jeśli się nie udało."""
        await self._ready.wait()
        if self.closed or self._session is None:
            raise BackendConnectionError(describe_error(self._error)) from self._error
        return self._session

    def close(self, reason: Optional[str] = None):
        """Zleca zamknięcie sesji (bez czekania). Żądania w toku dostaną błąd zamkniętego połączenia."""
        if reason and not self.closed:
            log_event(logging.WARNING, "backend_disconnected", server=self.server_name,
                      transport=self.config.transport, reason=reason)
        self.closed = True
        if self._ready.is_set():
            self._stop.set()
        else:
            # Połączenie jeszcze się nawiązuje - przerywamy próbę
            self.task.cancel()


class SessionPool:
    """Trwałe sesje MCP z serwerami podrzędnymi - jedna współdzielona sesja na serwer."""

    def __init__(self, opener: Opener = open_session, clock: Callable[[], float] = time.monotonic):
        self._opener = opener
        self._clock = clock
        self._sessions: Dict[str, _PooledSession] = {}
        # Zadania zamykanych sesji - trzymamy referencje, żeby asyncio nie usunęło ich w trakcie pracy
        self._closing: Set[asyncio.Task] = set()
        # Przyczyna ostatniej utraty połączenia z serwerem (do statusu w GET /api/servers)
        self._last_errors: Dict[str, str] = {}

    def _current(self, server_name: str, config: ServerConfig) -> _PooledSession:
        """Zwraca aktualną sesję serwera albo zaczyna nową (brak sesji, zerwana, zmieniona konfiguracja).

        Funkcja nie zawiera żadnego `await`, więc równoległe żądania nie utworzą dwóch sesji naraz.
        """
        entry = self._sessions.get(server_name)
        if entry is not None and not entry.closed and entry.config == config:
            return entry
        if entry is not None:
            self._discard(entry)
        entry = _PooledSession(server_name, config, self._opener, self._clock())
        self._sessions[server_name] = entry
        return entry

    def _discard(self, entry: _PooledSession, reason: Optional[str] = None):
        if self._sessions.get(entry.server_name) is entry:
            del self._sessions[entry.server_name]
        if reason:
            self._last_errors[entry.server_name] = reason
        entry.close(reason)
        if not entry.task.done():
            self._closing.add(entry.task)
            entry.task.add_done_callback(self._closing.discard)

    async def _ready_session(self, server_name: str, config: ServerConfig):
        entry = self._current(server_name, config)
        try:
            session = await entry.wait_ready()
        except BackendConnectionError as e:
            self._discard(entry, reason=f"connect failed: {e}")
            raise
        self._last_errors.pop(server_name, None)

        if self._clock() - entry.last_used > IDLE_CHECK_AFTER:
            # Długo nieużywana sesja mogła zostać zerwana (np. restart serwera) - sprawdzamy ją pingiem
            try:
                async with asyncio.timeout(PING_TIMEOUT):
                    await ping(session)
            except Exception as e:
                self._discard(entry, reason=f"ping failed: {describe_error(e)}")
                entry = self._current(server_name, config)
                try:
                    session = await entry.wait_ready()
                except BackendConnectionError as e:
                    self._discard(entry, reason=f"connect failed: {e}")
                    raise
                self._last_errors.pop(server_name, None)
        return entry, session

    @asynccontextmanager
    async def session(self, server_name: str, config: ServerConfig) -> AsyncIterator[ClientSession]:
        """Udostępnia gotową sesję z serwerem na czas jednego żądania.

        Sesja nie jest zamykana po wyjściu z bloku - zostaje w puli dla kolejnych żądań.
        Błąd połączenia zgłoszony w bloku powoduje odrzucenie sesji (następne żądanie otworzy nową).
        """
        entry, session = await self._ready_session(server_name, config)
        try:
            yield session
        except Exception as e:
            if is_connection_error(e):
                self._discard(entry, reason=describe_error(e))
            raise
        else:
            entry.last_used = self._clock()

    def status(self, server_name: str) -> dict:
        """Ostatni znany stan połączenia z serwerem (bez łączenia się z nim).

        - "connected": sesja jest otwarta (idle_s: ile sekund minęło od ostatniego użycia,
          protocol_version: uzgodniona wersja protokołu, server_info: implementacja serwera),
        - "connecting": trwa nawiązywanie sesji,
        - "disconnected": połączenie się nie udało albo zostało zerwane (last_error: przyczyna);
          następne żądanie spróbuje połączyć się ponownie,
        - "not_connected": serwer nie był jeszcze używany (sesje otwierane są przy pierwszym użyciu).
        """
        entry = self._sessions.get(server_name)
        if entry is not None:
            if not entry.closed:
                if entry.ready:
                    return {"state": "connected", "idle_s": round(self._clock() - entry.last_used, 1),
                            **describe_session(entry.session)}
                return {"state": "connecting"}
            # Sesja zerwana w tle (np. koniec procesu stdio), jeszcze nieodrzucona przez pulę
            return {"state": "disconnected", "last_error": describe_error(entry.error)}
        if server_name in self._last_errors:
            return {"state": "disconnected", "last_error": self._last_errors[server_name]}
        return {"state": "not_connected"}

    async def check(self, server_name: str, config: ServerConfig, timeout: float = CHECK_TIMEOUT) -> dict:
        """Aktywnie sprawdza serwer: nawiązuje sesję (jeśli jej nie ma) i wysyła ping MCP.

        Zwraca stan jak status(); przy niepowodzeniu dodaje check_error z przyczyną.
        Udane sprawdzenie zostawia otwartą sesję, z której skorzystają kolejne żądania.
        """
        try:
            async with asyncio.timeout(timeout):
                async with self.session(server_name, config) as session:
                    await ping(session)
        except Exception as e:
            return {**self.status(server_name), "check_error": describe_error(e)}
        return self.status(server_name)

    def remove(self, server_name: str) -> bool:
        """Zamyka sesję serwera usuniętego z rejestru lub zmienionego (bez czekania na zamknięcie).

        Żądania w toku do tego serwera dostaną błąd zamkniętego połączenia.
        Zwraca True, jeśli była otwarta sesja do zamknięcia.
        """
        self._last_errors.pop(server_name, None)
        entry = self._sessions.get(server_name)
        if entry is None:
            return False
        was_open = not entry.closed
        self._discard(entry)
        return was_open

    async def close(self):
        """Zamyka wszystkie sesje (przy zatrzymaniu bramy); procesy serwerów stdio są kończone."""
        for entry in list(self._sessions.values()):
            self._discard(entry)
        tasks = list(self._closing)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


# Globalna pula współdzielona przez router bramy
session_pool = SessionPool()

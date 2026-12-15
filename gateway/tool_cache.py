"""Pamięć podręczna list narzędzi serwerów MCP.

Bez niej każde tools/list bramy odpytywało wszystkie serwery, co ma dwa koszty:
- czas listowania rośnie liniowo z liczbą serwerów (pomiar: ok. 2,3 ms na serwer),
- w wersji protokołu 2026-07-28 serwer przy każdym tools/call przez Streamable HTTP musi sprawdzić
  nagłówki żądania względem schematu narzędzia, więc SDK wywołuje handler tools/list bramy przy
  KAŻDYM wywołaniu narzędzia - bez pamięci podręcznej każde wywołanie odpytywałoby wszystkie serwery.

Zasady:
- lista narzędzi serwera jest ważna przez `ttl` sekund (GATEWAY_TOOLS_CACHE_TTL, domyślnie 30 s;
  0 wyłącza pamięć podręczną), potem pobierana ponownie przy najbliższym listowaniu,
- nieudane pobranie (serwer niedostępny) jest zapamiętywane na `failure_ttl` sekund: przez ten czas
  niedostępny serwer jest pomijany od razu, zamiast przy każdym listowaniu czekać na limit czasu,
- wpis dotyczy konkretnej konfiguracji serwera - po jej zmianie (np. przez API) lista jest pobierana
  na nowo, a usunięcie serwera usuwa wpis,
- równoczesne listowania przy braku ważnego wpisu czekają na jedno wspólne pobranie,
  więc serwer nie jest odpytywany wielokrotnie naraz.
"""
import asyncio
import os
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Dict, Optional, Tuple

from mcp.types import Tool

from gateway.config import ServerConfig

TOOLS_TTL = float(os.getenv("GATEWAY_TOOLS_CACHE_TTL", "30"))
FAILURE_TTL = 10.0

# Funkcja pobierająca listę narzędzi z serwera; None oznacza, że serwer nie odpowiedział
Fetcher = Callable[[], Awaitable[Optional[list[Tool]]]]


@dataclass
class _Entry:
    config: ServerConfig
    tools: list[Tool]
    expires: float


class ToolCache:
    def __init__(self, ttl: float = TOOLS_TTL, failure_ttl: float = FAILURE_TTL,
                 clock: Callable[[], float] = time.monotonic):
        self.ttl = ttl
        self.failure_ttl = failure_ttl
        self._clock = clock
        self._entries: Dict[str, _Entry] = {}
        # Trwające pobrania: serwer -> (konfiguracja, zadanie), wspólne dla równoczesnych listowań
        self._pending: Dict[str, Tuple[ServerConfig, asyncio.Task]] = {}

    async def get(self, server_name: str, config: ServerConfig, fetch: Fetcher) -> list[Tool]:
        """Lista narzędzi serwera: z pamięci, a gdy wpis wygasł lub go nie ma - pobrana przez `fetch`."""
        entry = self._entries.get(server_name)
        if entry is not None and entry.config == config and self._clock() < entry.expires:
            return entry.tools

        pending = self._pending.get(server_name)
        if pending is None or pending[0] != config:
            task = asyncio.ensure_future(self._refresh(server_name, config, fetch))
            self._pending[server_name] = (config, task)
        else:
            task = pending[1]
        # shield: przerwanie jednego czekającego (np. przekroczony czas klienta) nie przerywa
        # pobrania, na które czekają też inni
        return await asyncio.shield(task)

    async def _refresh(self, server_name: str, config: ServerConfig, fetch: Fetcher) -> list[Tool]:
        task = asyncio.current_task()
        try:
            tools = await fetch()
            # Wynik zapisujemy tylko, jeśli serwera w międzyczasie nie usunięto ani nie zmieniono
            if self._pending.get(server_name, (None, None))[1] is task:
                ttl = self.ttl if tools is not None else self.failure_ttl
                self._entries[server_name] = _Entry(config, tools or [], self._clock() + ttl)
            return tools or []
        finally:
            if self._pending.get(server_name, (None, None))[1] is task:
                del self._pending[server_name]

    def discard(self, server_name: str):
        """Usuwa listę serwera (serwer usunięty z rejestru albo zmieniony)."""
        self._entries.pop(server_name, None)
        self._pending.pop(server_name, None)

    def clear(self):
        self._entries.clear()
        self._pending.clear()

"""Metryki wywołań narzędzi przechowywane w pamięci bramy (udostępniane przez /api/metrics).

Każde wywołanie tools/call jest liczone w kilku przekrojach: łącznie, per klient, per serwer
i per narzędzie. Dla każdego przekroju brama zna liczbę wywołań, liczbę błędów z podziałem
na przyczyny (status) oraz rozkład opóźnień (p50, p95, p99).

Pamięć jest ograniczona z dwóch stron:
- percentyle liczone są z ostatnich LATENCY_WINDOW wywołań (okno przesuwne), a nie ze
  wszystkich od startu - inaczej lista czasów rosłaby bez końca przy długim działaniu,
- liczba kluczy w jednym przekroju jest ograniczona do MAX_KEYS - nazwę narzędzia podaje
  klient, więc bez limitu mógłby on zapełnić pamięć wywołaniami wymyślonych nazw.
  Wywołania dla kolejnych kluczy są sumowane pod jednym dodatkowym kluczem OTHER_KEY.
"""
import math
from collections import deque
from typing import Optional

LATENCY_WINDOW = 1000
MAX_KEYS = 200
OTHER_KEY = "_other"

# Statusy, przy których brama zadziałała poprawnie: wywołanie dotarło do serwera i wróciło.
# "tool_error" to błąd zgłoszony przez samo narzędzie (np. złe argumenty), nie przez bramę.
SUCCESS_STATUSES = frozenset({"ok", "tool_error"})


def percentile(sorted_values: list[float], p: float) -> Optional[float]:
    """Percentyl metodą najbliższej rangi; None, gdy brak próbek."""
    if not sorted_values:
        return None
    rank = math.ceil(p / 100 * len(sorted_values))
    return sorted_values[max(rank, 1) - 1]


class CallStats:
    """Liczniki i okno opóźnień dla jednego klucza (np. jednego serwera)."""

    def __init__(self, window: int = LATENCY_WINDOW):
        self.calls = 0
        self.errors = 0
        self.statuses: dict[str, int] = {}
        self.latencies: deque[float] = deque(maxlen=window)

    def record(self, status: str, latency_ms: float, forwarded: bool):
        self.calls += 1
        if status not in SUCCESS_STATUSES:
            self.errors += 1
        self.statuses[status] = self.statuses.get(status, 0) + 1
        if forwarded:
            self.latencies.append(latency_ms)

    def snapshot(self) -> dict:
        values = sorted(self.latencies)
        return {
            "calls": self.calls,
            "errors": self.errors,
            "error_rate": round(self.errors / self.calls, 4) if self.calls else 0.0,
            "statuses": dict(sorted(self.statuses.items())),
            "latency_ms": {
                "samples": len(values),
                "avg": round(sum(values) / len(values), 3) if values else None,
                "p50": percentile(values, 50),
                "p95": percentile(values, 95),
                "p99": percentile(values, 99),
                "max": values[-1] if values else None,
            },
        }


class StatsGroup:
    """Przekrój metryk (np. "per serwer"): słownik klucz -> CallStats z limitem liczby kluczy."""

    def __init__(self, max_keys: int = MAX_KEYS, window: int = LATENCY_WINDOW):
        self.max_keys = max_keys
        self.window = window
        self.stats: dict[str, CallStats] = {}

    def get(self, key: str) -> CallStats:
        if key not in self.stats and len(self.stats) >= self.max_keys:
            key = OTHER_KEY
        if key not in self.stats:
            self.stats[key] = CallStats(self.window)
        return self.stats[key]

    def snapshot(self) -> dict:
        return {key: stats.snapshot() for key, stats in sorted(self.stats.items())}


class MetricsRegistry:
    """Rejestr metryk wywołań narzędzi (jeden na proces bramy)."""

    def __init__(self, window: int = LATENCY_WINDOW, max_keys: int = MAX_KEYS):
        self.window = window
        self.total = CallStats(window)
        self.clients = StatsGroup(max_keys, window)
        self.servers = StatsGroup(max_keys, window)
        self.tools = StatsGroup(max_keys, window)

    def record_call(self, status: str, latency_ms: float, client: Optional[str] = None,
                    server: Optional[str] = None, tool: Optional[str] = None):
        """Zapisuje jedno wywołanie tools/call.

        server i tool podaje się tylko dla wywołań przekazanych do serwera z rejestru. Wywołania
        odrzucone wcześniej (brak uprawnień, limit, nieznany serwer) liczą się łącznie i per klient,
        ale nie tworzą kluczy serwerów i narzędzi o nazwach wymyślonych przez klienta. Ich czas
        (ułamek milisekundy) nie trafia też do rozkładu opóźnień, żeby nie zaniżać percentyli.
        """
        forwarded = server is not None
        self.total.record(status, latency_ms, forwarded)
        if client is not None:
            self.clients.get(client).record(status, latency_ms, forwarded)
        if forwarded:
            self.servers.get(server).record(status, latency_ms, forwarded)
            if tool is not None:
                self.tools.get(tool).record(status, latency_ms, forwarded)

    def get_stats(self) -> dict:
        return {
            "latency_window": self.window,
            "total": self.total.snapshot(),
            "clients": self.clients.snapshot(),
            "servers": self.servers.snapshot(),
            "tools": self.tools.snapshot(),
        }


metrics_registry = MetricsRegistry()

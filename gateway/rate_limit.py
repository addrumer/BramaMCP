import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional

from gateway.config import RateLimitConfig

# Limitowanie liczby żądań klientów algorytmem "kubełka z żetonami" (token bucket).
#
# Każdy klient z limitem ma własny kubełek mieszczący `calls` żetonów. Każde żądanie zabiera
# jeden żeton. Żetony dosypują się w stałym tempie: `calls` żetonów na `period` sekund.
# Pusty kubełek = żądanie odrzucone, a klient dostaje informację, za ile sekund spróbować ponownie.
#
# Przykład: limit 10 żądań na 60 s. Klient może wysłać naraz do 10 żądań (pełny kubełek),
# a potem średnio jedno żądanie co 6 s (tyle trwa dosypanie jednego żetonu).
#
# Stan kubełków jest w pamięci procesu bramy. Przy kilku instancjach bramy za load balancerem
# każda instancja liczy limit osobno - wspólny limit wymagałby współdzielonego magazynu (np. Redis).


@dataclass
class TokenBucket:
    capacity: float           # pojemność kubełka = maksymalna liczba żądań naraz
    refill_per_second: float  # tempo dosypywania żetonów
    tokens: float             # aktualna liczba żetonów
    updated_at: float         # chwila ostatniego przeliczenia (zegar monotoniczny)

    def try_take(self, now: float) -> float:
        """Próbuje zabrać jeden żeton. Zwraca 0, jeśli się udało, albo liczbę sekund do pojawienia się żetonu."""
        # Dosypujemy żetony za czas, który minął od ostatniego żądania (nie więcej niż pojemność)
        elapsed = max(0.0, now - self.updated_at)
        self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_per_second)
        self.updated_at = now

        if self.tokens >= 1:
            self.tokens -= 1
            return 0.0
        return (1 - self.tokens) / self.refill_per_second


class RateLimiter:
    """Kubełki wszystkich klientów. Brama korzysta z jednej, wspólnej instancji (`rate_limiter`)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        # Zegar można podmienić w testach, żeby nie czekać naprawdę
        self._clock = clock
        self._buckets: Dict[str, TokenBucket] = {}

    def check(self, client_name: str, limit: Optional[RateLimitConfig]) -> float:
        """Rejestruje żądanie klienta. Zwraca 0, jeśli żądanie mieści się w limicie,
        albo liczbę sekund, po której klient może spróbować ponownie."""
        if limit is None:
            return 0.0

        now = self._clock()
        bucket = self._buckets.get(client_name)
        if bucket is None:
            # Nowy klient zaczyna z pełnym kubełkiem
            bucket = TokenBucket(
                capacity=limit.calls,
                refill_per_second=limit.calls / limit.period,
                tokens=limit.calls,
                updated_at=now,
            )
            self._buckets[client_name] = bucket
        return bucket.try_take(now)

    def reset(self) -> None:
        """Usuwa stan wszystkich kubełków (używane w testach)."""
        self._buckets.clear()


rate_limiter = RateLimiter()

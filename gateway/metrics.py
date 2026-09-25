import statistics
from typing import List, Dict

# Rejestr metryk telemetrii działający w pamięci operacyjnej bramy.
# Śledzi czas obsługi wywołań narzędziowych (latency) oraz statusy sukcesu/błędów.
class MetricsRegistry:
    def __init__(self):
        self.total_requests = 0
        self.total_errors = 0
        self.call_latencies: List[float] = []

    def record_call(self, latency_ms: float, error: bool = False):
        """Zapisuje pojedyncze wywołanie narzędzia wraz z narzutem czasowym."""
        self.total_requests += 1
        if error:
            self.total_errors += 1
        self.call_latencies.append(latency_ms)

    def get_stats(self) -> Dict:
        """Zwraca zagregowane statystyki: medianę (p50), 95. percentyl (p95), 99. percentyl i średnią."""
        sorted_latencies = sorted(self.call_latencies)
        count = len(sorted_latencies)
        
        def percentile(p):
            if not count: return 0.0
            idx = int((p / 100.0) * count)
            return sorted_latencies[min(idx, count - 1)]

        return {
            "total_requests": self.total_requests,
            "total_errors": self.total_errors,
            "p50_latency_ms": percentile(50),
            "p95_latency_ms": percentile(95),
            "p99_latency_ms": percentile(99),
            "avg_latency_ms": statistics.mean(sorted_latencies) if count else 0.0
        }

metrics_registry = MetricsRegistry()

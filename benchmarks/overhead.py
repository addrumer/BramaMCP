"""Pomiar narzutu czasowego (latency overhead) wprowadzanego przez bramę MCP.

Skrypt sam uruchamia całe środowisko testowe (bez Dockera):
  - serwer matematyczny w trybach SSE i Streamable HTTP (osobne procesy),
  - bramę z konfiguracją wskazującą ten serwer przez trzy transporty (SSE, Streamable HTTP, stdio).

Dla każdego transportu to samo wywołanie narzędzia `calculate` jest mierzone dwukrotnie:
  - bezpośrednio:  klient --(transport)--> serwer
  - przez bramę:   klient --(SSE albo Streamable HTTP, opcja --gateway-transport)--> brama --(transport)--> serwer
Narzut bramy = różnica opóźnień obu ścieżek.

Mierzone są dwa scenariusze:
  - sekwencyjny: jeden klient, kolejne wywołania jedno po drugim (czyste opóźnienie),
  - współbieżny: kilku klientów naraz (opóźnienie i przepustowość pod obciążeniem).

Uruchomienie (z katalogu głównego repozytorium):
    python benchmarks/overhead.py --label przed_pula
Wynik: benchmarks/results/overhead_<label>.json, wykres: python benchmarks/plot_overhead.py
"""
import argparse
import asyncio
import json
import os
import platform
import secrets
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from gateway.config import ServerConfig  # noqa: E402
from gateway.transports import open_session  # noqa: E402

RESULTS_DIR = Path(__file__).resolve().parent / "results"
MATH_SERVER = ["-m", "mock_servers.math_server.main"]
TOOL_ARGUMENTS = {"expression": "2 + 2"}
TRANSPORTS = ["streamable_http", "sse", "stdio"]


# --- Uruchamianie środowiska ---

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_port(port: int, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"Proces na porcie {port} nie wystartował w {timeout} s")


@contextmanager
def environment(gateway_transport: str, protocol: str = "auto"):
    """Uruchamia serwery i bramę; zwraca konfiguracje połączeń dla obu ścieżek pomiaru.

    protocol ("auto" albo "legacy") dotyczy wszystkich połączeń: klient -> serwer (ścieżka
    bezpośrednia), klient -> brama i brama -> serwer, więc obie ścieżki używają tej samej wersji.
    """
    sse_port, http_port, gateway_port = free_port(), free_port(), free_port()
    client_key = secrets.token_urlsafe(32)
    stdio_server = {"transport": "stdio", "command": "python", "args": [*MATH_SERVER, "--transport", "stdio"],
                    "protocol": protocol}

    gateway_config = {
        "servers": {
            "math_sse": {"transport": "sse", "url": f"http://127.0.0.1:{sse_port}/sse", "protocol": protocol},
            "math_http": {"transport": "streamable_http", "url": f"http://127.0.0.1:{http_port}/mcp",
                          "protocol": protocol},
            "math_stdio": stdio_server,
        },
        "clients": {"benchmark": {"key_env": "BENCHMARK_CLIENT_KEY", "allowed_tools": ["*"]}},
    }
    config_file = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8")
    yaml.safe_dump(gateway_config, config_file)
    config_file.close()

    env = {
        **os.environ,
        "GATEWAY_CONFIG_PATH": config_file.name,
        "GATEWAY_ADMIN_KEY": secrets.token_urlsafe(32),
        "BENCHMARK_CLIENT_KEY": client_key,
    }
    commands = [
        ([sys.executable, *MATH_SERVER, "--transport", "sse", "--port", str(sse_port)], sse_port),
        ([sys.executable, *MATH_SERVER, "--transport", "streamable-http", "--port", str(http_port)], http_port),
        # Brama uruchomiona przez uvicorn na wolnym porcie; --log-level warning wycisza tylko logi
        # dostępowe uvicorna - logi zdarzeń bramy (JSON, poziom INFO) są zapisywane jak w produkcji
        ([sys.executable, "-m", "uvicorn", "gateway.main:app", "--port", str(gateway_port),
          "--log-level", "warning"], gateway_port),
    ]

    processes = []
    try:
        for command, port in commands:
            processes.append(subprocess.Popen(
                command, cwd=REPO_ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ))
            wait_for_port(port)

        gateway_path = "/sse" if gateway_transport == "sse" else "/mcp"
        gateway = ServerConfig(
            transport=gateway_transport, url=f"http://127.0.0.1:{gateway_port}{gateway_path}",
            headers={"Authorization": f"Bearer {client_key}"}, protocol=protocol,
        )
        yield {
            "streamable_http": {
                "direct": (ServerConfig(**gateway_config["servers"]["math_http"]), "calculate"),
                "gateway": (gateway, "math_http__calculate"),
            },
            "sse": {
                "direct": (ServerConfig(**gateway_config["servers"]["math_sse"]), "calculate"),
                "gateway": (gateway, "math_sse__calculate"),
            },
            "stdio": {
                "direct": (ServerConfig(**stdio_server, cwd=str(REPO_ROOT)), "calculate"),
                "gateway": (gateway, "math_stdio__calculate"),
            },
        }
    finally:
        for process in processes:
            process.terminate()
            process.wait(timeout=10)
        os.unlink(config_file.name)


# --- Pomiary ---

def summarize(latencies: list[float], errors: int, wall_time_s: float | None = None) -> dict:
    """Statystyki opóźnień w milisekundach."""
    percentiles = statistics.quantiles(latencies, n=100, method="inclusive")
    stats = {
        "calls": len(latencies) + errors,
        "errors": errors,
        "mean_ms": round(statistics.mean(latencies), 3),
        "stdev_ms": round(statistics.stdev(latencies), 3),
        "min_ms": round(min(latencies), 3),
        "p50_ms": round(percentiles[49], 3),
        "p95_ms": round(percentiles[94], 3),
        "p99_ms": round(percentiles[98], 3),
        "max_ms": round(max(latencies), 3),
    }
    if wall_time_s is not None:
        stats["wall_time_s"] = round(wall_time_s, 3)
        stats["throughput_rps"] = round(len(latencies) / wall_time_s, 1)
    return stats


async def run_calls(session, tool: str, count: int, latencies: list[float]) -> int:
    """Wykonuje `count` wywołań narzędzia w jednej sesji, dopisuje opóźnienia [ms], zwraca liczbę błędów."""
    errors = 0
    for _ in range(count):
        start = time.perf_counter()
        result = await session.call_tool(tool, TOOL_ARGUMENTS)
        elapsed_ms = (time.perf_counter() - start) * 1000
        # Wywołanie zakończone błędem (isError) nie jest wliczane do opóźnień
        if result.is_error or result.content[0].text != "4":
            errors += 1
        else:
            latencies.append(elapsed_ms)
    return errors


async def measure_sequential(target, calls: int, warmup: int) -> dict:
    """Jeden klient, jedna sesja MCP, wywołania jedno po drugim."""
    config, tool = target
    async with open_session(config) as session:
        await run_calls(session, tool, warmup, [])  # rozgrzewka - nie wliczana do wyników
        latencies: list[float] = []
        errors = await run_calls(session, tool, calls, latencies)
    return summarize(latencies, errors)


async def measure_concurrent(target, calls: int, concurrency: int, warmup: int) -> dict:
    """`concurrency` klientów naraz, każdy z własną sesją; łącznie `calls` wywołań."""
    config, tool = target
    latencies: list[float] = []
    per_client = calls // concurrency
    started = asyncio.Event()
    ready = 0

    async def client():
        nonlocal ready
        async with open_session(config) as session:
            await run_calls(session, tool, warmup, [])
            ready += 1
            if ready == concurrency:
                started.set()
            await started.wait()  # wszyscy klienci startują pomiar jednocześnie
            errors = await run_calls(session, tool, per_client, latencies)
            # Koniec pomiaru tego klienta - zamykanie sesji (np. kończenie procesu stdio) się nie wlicza
            return errors, time.perf_counter()

    tasks = [asyncio.create_task(client()) for _ in range(concurrency)]
    await started.wait()
    start = time.perf_counter()
    finished = await asyncio.gather(*tasks)
    errors = sum(e for e, _ in finished)
    wall_time = max(end for _, end in finished) - start
    return summarize(latencies, errors, wall_time)


def overhead(direct: dict, gateway: dict) -> dict:
    return {
        "p50_ms": round(gateway["p50_ms"] - direct["p50_ms"], 3),
        "p95_ms": round(gateway["p95_ms"] - direct["p95_ms"], 3),
        "mean_ms": round(gateway["mean_ms"] - direct["mean_ms"], 3),
    }


async def run(args) -> dict:
    results = {}
    with environment(args.gateway_transport, args.protocol) as targets:
        for transport in args.transports:
            results[transport] = {}
            for scenario in ("sequential", "concurrent"):
                measured = {}
                for path in ("direct", "gateway"):
                    print(f"  {transport:16} {scenario:10} {path:8} ...", end="", flush=True)
                    if scenario == "sequential":
                        stats = await measure_sequential(targets[transport][path], args.calls, args.warmup)
                    else:
                        stats = await measure_concurrent(
                            targets[transport][path], args.calls, args.concurrency, args.warmup)
                    print(f" p50 = {stats['p50_ms']:8.2f} ms   p95 = {stats['p95_ms']:8.2f} ms"
                          + (f"   {stats['throughput_rps']:7.1f} wywołań/s" if "throughput_rps" in stats else "")
                          + (f"   BŁĘDY: {stats['errors']}" if stats["errors"] else ""))
                    measured[path] = stats
                measured["overhead"] = overhead(measured["direct"], measured["gateway"])
                results[transport][scenario] = measured
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", default="wynik", help="nazwa pomiaru, np. przed_pula (część nazwy pliku)")
    parser.add_argument("--calls", type=int, default=200, help="liczba mierzonych wywołań na scenariusz")
    parser.add_argument("--warmup", type=int, default=10, help="liczba wywołań rozgrzewających (na klienta)")
    parser.add_argument("--concurrency", type=int, default=10, help="liczba klientów w scenariuszu współbieżnym")
    parser.add_argument("--transports", nargs="+", choices=TRANSPORTS, default=TRANSPORTS,
                        help="transporty brama -> serwer (domyślnie wszystkie)")
    parser.add_argument("--gateway-transport", choices=["sse", "streamable_http"], default="sse",
                        help="transport klient -> brama: SSE (/sse) albo Streamable HTTP (/mcp)")
    parser.add_argument("--protocol", choices=["auto", "legacy"], default="auto",
                        help="uzgadnianie wersji MCP we wszystkich połączeniach: auto (2026-07-28) "
                             "albo legacy (initialize, 2025-11-25)")
    args = parser.parse_args()

    print(f"Pomiar narzutu bramy: {args.calls} wywołań, współbieżność {args.concurrency}, "
          f"klient -> brama: {args.gateway_transport}, protokół: {args.protocol}")
    results = asyncio.run(run(args))

    report = {
        "label": args.label,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "parameters": vars(args),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "mcp": version("mcp"),
        },
        "results": results,
    }
    RESULTS_DIR.mkdir(exist_ok=True)
    output = RESULTS_DIR / f"overhead_{args.label}.json"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\nNarzut bramy (mediana, scenariusz sekwencyjny):")
    for transport, data in results.items():
        o = data["sequential"]["overhead"]
        print(f"  {transport:16} +{o['p50_ms']:.2f} ms")
    print(f"\nWyniki zapisano w {output.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()

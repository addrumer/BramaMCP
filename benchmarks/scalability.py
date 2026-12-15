"""Pomiary skalowalności bramy MCP.

Skrypt sam uruchamia całe środowisko (bez Dockera). Dwa eksperymenty:

1. servers - liczba serwerów MCP za bramą (domyślnie 1, 5, 10, 20, 30, 50).
   Uruchamia serwery matematyczne (Streamable HTTP, osobne procesy) i bramę z jednym z nich, a kolejne
   serwery dodaje w trakcie działania bramy przez API administracyjne. Dla każdej liczby serwerów mierzy:
   - tools/list: brama scala listy narzędzi wszystkich serwerów,
   - tools/call: wywołanie narzędzia jednego serwera (routing nie powinien zależeć od liczby serwerów).
   Pomiar wykonywany jest dwa razy: z pamięcią podręczną list narzędzi i bez niej
   (GATEWAY_TOOLS_CACHE_TTL=0, brama odpytuje wtedy wszystkie serwery przy każdym listowaniu).

2. clients - liczba jednoczesnych klientów (domyślnie 1, 5, 10, 25, 50) i liczba instancji bramy
   (domyślnie 1, 2, 4). Każda instancja bramy ma własny serwer stdio (proces potomny w puli sesji),
   klienci łączą się przez bezstanowy endpoint /mcp i są przydzielani do instancji po kolei, tak jak
   rozdzielałby połączenia load balancer. Mierzy opóźnienie wywołania i przepustowość. Obciążenie
   generuje kilka procesów naraz (--load-processes), żeby sam generator nie ograniczał wyniku.

Klient łączy się z bramą przez Streamable HTTP (/mcp), wersja protokołu zależy od --protocol (domyślnie
auto, czyli 2026-07-28, także między bramą a serwerami). Wynik: benchmarks/results/scalability_<label>.json,
wykresy: python benchmarks/plot_scalability.py

Uruchomienie (z katalogu głównego repozytorium):
    python benchmarks/scalability.py --label wynik
"""
import argparse
import asyncio
import json
import math
import multiprocessing
import os
import platform
import secrets
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.metadata import version

import httpx2
import yaml

from overhead import (
    MATH_SERVER, REPO_ROOT, RESULTS_DIR, free_port, run_calls, summarize, wait_for_port,
)
from gateway.config import ServerConfig
from gateway.transports import open_session

CLIENT_KEY_ENV = "BENCHMARK_CLIENT_KEY"


# --- Uruchamianie procesów ---

@contextmanager
def processes():
    """Uruchamia procesy pomocnicze i kończy je wszystkie przy wyjściu z bloku."""
    started: list[subprocess.Popen] = []

    def start(command: list[str], env: dict | None = None) -> subprocess.Popen:
        process = subprocess.Popen(command, cwd=REPO_ROOT, env=env or os.environ,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        started.append(process)
        return process

    try:
        yield start
    finally:
        for process in started:
            process.terminate()
        for process in started:
            process.wait(timeout=15)


@contextmanager
def gateway_environment(servers: dict, extra_env: dict | None = None):
    """Plik konfiguracyjny bramy i zmienne środowiskowe z kluczami (losowymi dla każdego pomiaru)."""
    keys = {"admin": secrets.token_urlsafe(32), "client": secrets.token_urlsafe(32)}
    config = {
        "servers": servers,
        "clients": {"benchmark": {"key_env": CLIENT_KEY_ENV, "allowed_tools": ["*"]}},
    }
    config_file = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8")
    yaml.safe_dump(config, config_file)
    config_file.close()
    env = {**os.environ, "GATEWAY_CONFIG_PATH": config_file.name,
           "GATEWAY_ADMIN_KEY": keys["admin"], CLIENT_KEY_ENV: keys["client"], **(extra_env or {})}
    try:
        yield env, keys
    finally:
        os.unlink(config_file.name)


def gateway_command(port: int) -> list[str]:
    # --log-level warning wycisza tylko logi dostępowe uvicorna; logi zdarzeń bramy działają jak w produkcji
    return [sys.executable, "-m", "uvicorn", "gateway.main:app", "--port", str(port), "--log-level", "warning"]


def gateway_target(port: int, client_key: str, protocol: str = "auto") -> ServerConfig:
    """Połączenie klienta z bramą przez bezstanowy endpoint Streamable HTTP."""
    return ServerConfig(transport="streamable_http", url=f"http://127.0.0.1:{port}/mcp",
                        headers={"Authorization": f"Bearer {client_key}"}, protocol=protocol)


# --- Eksperyment 1: liczba serwerów ---

async def run_lists(session, expected_tools: int, count: int, latencies: list[float]) -> int:
    """Wykonuje `count` żądań tools/list, dopisuje opóźnienia [ms], zwraca liczbę błędów."""
    errors = 0
    for _ in range(count):
        start = time.perf_counter()
        result = await session.list_tools()
        elapsed_ms = (time.perf_counter() - start) * 1000
        # Niepełna lista (np. serwer nie odpowiedział) to błąd pomiaru, a nie szybsza odpowiedź
        if len(result.tools) != expected_tools:
            errors += 1
        else:
            latencies.append(elapsed_ms)
    return errors


# Warianty eksperymentu 1: czas ważności list narzędzi w pamięci podręcznej bramy (0 = wyłączona)
CACHE_VARIANTS = {"cache": "30", "no_cache": "0"}


async def measure_server_counts(counts: list[int], servers: dict, gateway_port: int, keys: dict, args) -> list:
    """Dodaje kolejne serwery przez API i dla każdej ich liczby mierzy tools/list i tools/call."""
    names = list(servers)
    results = []
    admin_headers = {"Authorization": f"Bearer {keys['admin']}"}
    async with httpx2.AsyncClient(headers=admin_headers) as admin, \
            open_session(gateway_target(gateway_port, keys["client"], args.protocol)) as session:
        registered = 1
        for count in counts:
            # Kolejne serwery dodawane w trakcie działania bramy, bez restartu
            while registered < count:
                name = names[registered]
                response = await admin.post(f"http://127.0.0.1:{gateway_port}/api/servers",
                                            json={"name": name, **servers[name]})
                response.raise_for_status()
                registered += 1

            # Rozgrzewka otwiera sesje z nowo dodanymi serwerami (pula sesji)
            await run_lists(session, count, args.warmup, [])
            latencies = []
            errors = await run_lists(session, count, args.calls, latencies)
            list_stats = summarize(latencies, errors)

            await run_calls(session, "s01__calculate", args.warmup, [])
            latencies = []
            errors = await run_calls(session, "s01__calculate", args.calls, latencies)
            call_stats = summarize(latencies, errors)

            print(f"    serwery: {count:3d}   tools/list p50 = {list_stats['p50_ms']:7.2f} ms   "
                  f"tools/call p50 = {call_stats['p50_ms']:6.2f} ms"
                  + (f"   BŁĘDY: {list_stats['errors'] + call_stats['errors']}"
                     if list_stats["errors"] or call_stats["errors"] else ""), flush=True)
            results.append({"servers": count, "tools_list": list_stats, "tools_call": call_stats})
    return results


async def experiment_servers(args) -> dict:
    counts = sorted(args.server_counts)
    ports = [free_port() for _ in range(counts[-1])]
    servers = {
        f"s{i:02d}": {"transport": "streamable_http", "url": f"http://127.0.0.1:{port}/mcp",
                      "protocol": args.protocol}
        for i, port in enumerate(ports, start=1)
    }
    first = next(iter(servers))

    with processes() as start:
        print(f"  uruchamianie {len(ports)} serwerów MCP...", flush=True)
        for port in ports:
            start([sys.executable, *MATH_SERVER, "--transport", "streamable-http", "--port", str(port)])
        for port in ports:
            wait_for_port(port, timeout=120)

        # Punkt odniesienia: tools/list bezpośrednio do jednego serwera, bez bramy
        async with open_session(ServerConfig(**servers[first])) as direct:
            await run_lists(direct, 1, args.warmup, [])
            latencies: list[float] = []
            errors = await run_lists(direct, 1, args.calls, latencies)
            direct_list = summarize(latencies, errors)

        variants = {}
        for variant in args.cache_variants:
            print(f"  wariant: {variant} (GATEWAY_TOOLS_CACHE_TTL={CACHE_VARIANTS[variant]})", flush=True)
            # Nowa instancja bramy na każdy wariant - zaczyna z jednym serwerem i pustą pamięcią
            with processes() as start_gateway, gateway_environment(
                    {first: servers[first]}, {"GATEWAY_TOOLS_CACHE_TTL": CACHE_VARIANTS[variant]}) as (env, keys):
                gateway_port = free_port()
                start_gateway(gateway_command(gateway_port), env=env)
                wait_for_port(gateway_port)
                variants[variant] = {"points": await measure_server_counts(counts, servers, gateway_port, keys, args)}

    return {"direct_tools_list": direct_list, "variants": variants}


# --- Eksperyment 2: liczba klientów i instancji bramy ---
#
# Obciążenie generuje kilka procesów naraz (--load-processes): pojedynczy proces Pythona nie nadąża
# z wysyłaniem wywołań przez HTTP szybciej niż kilkaset na sekundę i sam stałby się wąskim gardłem,
# zaniżając wynik dla kilku instancji bramy.

TOOL = "math__calculate"


async def _client_worker(targets: list[dict], client_ids: list[int], calls_per_client: int, warmup: int, barrier):
    configs = [ServerConfig(**target) for target in targets]
    latencies: list[float] = []
    ready = 0
    all_ready = asyncio.Event()
    go = asyncio.Event()

    async def client(client_id: int):
        nonlocal ready
        # Klienci przydzielani do instancji bramy po kolei - jak przez load balancer
        async with open_session(configs[client_id % len(configs)]) as session:
            await run_calls(session, TOOL, warmup, [])
            ready += 1
            if ready == len(client_ids):
                all_ready.set()
            await go.wait()
            errors = await run_calls(session, TOOL, calls_per_client, latencies)
            return errors, time.time()

    async with asyncio.timeout(600):
        tasks = [asyncio.create_task(client(i)) for i in client_ids]
        await all_ready.wait()
        # Czekamy, aż wszystkie procesy generujące obciążenie będą gotowe, i startujemy razem
        await asyncio.to_thread(barrier.wait, 300)
        go.set()
        finished = await asyncio.gather(*tasks)
    return latencies, sum(e for e, _ in finished), max(t for _, t in finished)


def client_worker(targets: list[dict], client_ids: list[int], calls_per_client: int, warmup: int, barrier):
    """Proces generatora obciążenia: kilku klientów MCP we własnej pętli asyncio."""
    return asyncio.run(_client_worker(targets, client_ids, calls_per_client, warmup, barrier))


def measure_clients(targets: list[ServerConfig], clients: int, calls_per_client: int, warmup: int,
                    load_processes: int) -> dict:
    """`clients` klientów naraz, rozłożonych na kilka procesów; każdy klient ma własną sesję MCP."""
    workers = min(clients, load_processes)
    groups = [list(range(w, clients, workers)) for w in range(workers)]
    target_dicts = [t.model_dump() for t in targets]
    with multiprocessing.Manager() as manager, ProcessPoolExecutor(max_workers=workers) as pool:
        barrier = manager.Barrier(workers + 1)
        futures = [pool.submit(client_worker, target_dicts, group, calls_per_client, warmup, barrier)
                   for group in groups]
        barrier.wait(300)
        start = time.time()  # zegar systemowy - wspólny dla wszystkich procesów
        results = [future.result(timeout=900) for future in futures]
    latencies = [value for result in results for value in result[0]]
    errors = sum(result[1] for result in results)
    return summarize(latencies, errors, max(result[2] for result in results) - start)


def experiment_clients(args) -> dict:
    stdio_server = {"transport": "stdio", "command": "python",
                    "args": [*MATH_SERVER, "--transport", "stdio"], "cwd": str(REPO_ROOT),
                    "protocol": args.protocol}
    results = []
    for instances in sorted(args.instances):
        with processes() as start, gateway_environment({"math": stdio_server}) as (env, keys):
            ports = [free_port() for _ in range(instances)]
            for port in ports:
                start(gateway_command(port), env=env)
            for port in ports:
                wait_for_port(port)
            targets = [gateway_target(port, keys["client"], args.protocol) for port in ports]

            for clients in sorted(args.client_counts):
                # Co najmniej --min-calls pomiarów, także przy małej liczbie klientów
                per_client = max(args.calls_per_client, math.ceil(args.min_calls / clients))
                stats = measure_clients(targets, clients, per_client, args.warmup, args.load_processes)
                print(f"  instancje bramy: {instances}   klienci: {clients:3d}   p50 = {stats['p50_ms']:7.2f} ms   "
                      f"p95 = {stats['p95_ms']:7.2f} ms   {stats['throughput_rps']:7.1f} wywołań/s"
                      + (f"   BŁĘDY: {stats['errors']}" if stats["errors"] else ""), flush=True)
                results.append({"instances": instances, "clients": clients, "calls_per_client": per_client, **stats})
    return {"points": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", default="wynik", help="nazwa pomiaru (część nazwy pliku)")
    parser.add_argument("--experiments", nargs="+", choices=["servers", "clients"], default=["servers", "clients"])
    parser.add_argument("--server-counts", nargs="+", type=int, default=[1, 5, 10, 20, 30, 50])
    parser.add_argument("--cache-variants", nargs="+", choices=list(CACHE_VARIANTS), default=list(CACHE_VARIANTS),
                        help="eksperyment servers: z pamięcią podręczną list narzędzi i/lub bez niej")
    parser.add_argument("--protocol", choices=["auto", "legacy"], default="auto",
                        help="uzgadnianie wersji MCP we wszystkich połączeniach: auto (2026-07-28) "
                             "albo legacy (initialize, 2025-11-25)")
    parser.add_argument("--client-counts", nargs="+", type=int, default=[1, 5, 10, 25, 50])
    parser.add_argument("--instances", nargs="+", type=int, default=[1, 2, 4], help="liczby instancji bramy")
    parser.add_argument("--calls", type=int, default=100, help="liczba pomiarów na punkt w eksperymencie servers")
    parser.add_argument("--calls-per-client", type=int, default=20, help="wywołania na klienta (eksperyment clients)")
    parser.add_argument("--min-calls", type=int, default=200, help="minimalna łączna liczba wywołań na punkt")
    parser.add_argument("--warmup", type=int, default=5, help="wywołania rozgrzewające (na klienta)")
    parser.add_argument("--load-processes", type=int, default=8,
                        help="liczba procesów generujących obciążenie w eksperymencie clients")
    args = parser.parse_args()

    results = {}
    if "servers" in args.experiments:
        print("Eksperyment 1: liczba serwerów MCP za bramą")
        results["servers"] = asyncio.run(experiment_servers(args))
    if "clients" in args.experiments:
        print("Eksperyment 2: liczba klientów i instancji bramy")
        results["clients"] = experiment_clients(args)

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
    output = RESULTS_DIR / f"scalability_{args.label}.json"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nWyniki zapisano w {output.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()

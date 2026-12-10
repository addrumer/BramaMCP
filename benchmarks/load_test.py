import asyncio
import time
import json
import os
from mcp.client.sse import sse_client
from mcp.client.session import ClientSession

import traceback

# Asynchroniczny skrypt benchmarkujący bramę MCP pod kątem narzutu opóźnień (latency).
# Symuluje równoległe żądania od agentów AI i zapisuje wyniki do benchmarks/results.json.

GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8000/sse")
API_KEY = os.environ.get("GATEWAY_API_KEY", "")
if not API_KEY:
    raise SystemExit("Ustaw zmienną GATEWAY_API_KEY (ten sam klucz klienta, którego używa brama).")
NUM_REQUESTS = int(os.environ.get("NUM_REQUESTS", 50))
CONCURRENCY = int(os.environ.get("CONCURRENCY", 10))

async def perform_call(session, tool_name, args):
    """Wykonuje pojedyncze wywołanie narzędzia i mierzy czas odpowiedzi w milisekundach."""
    start = time.perf_counter()
    try:
        # Limit 5s na pojedyncze wywołanie narzędzia
        async with asyncio.timeout(5.0):
            await session.call_tool(tool_name, args)
        success = True
    except Exception as e:
        success = False
    return (time.perf_counter() - start) * 1000, success

async def worker(queue, results):
    """Worker pobierający zadania z kolejki w ramach pojedynczej sesji SSE."""
    headers = {"Authorization": f"Bearer {API_KEY}"}
    try:
        async with sse_client(GATEWAY_URL, headers=headers, timeout=5.0) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                async with asyncio.timeout(5.0):
                    await session.initialize()
                
                while True:
                    try:
                        task = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                        
                    lat, success = await perform_call(session, task["tool_name"], task["args"])
                    results.append({"latency_ms": lat, "success": success})
                    queue.task_done()
    except Exception as e:
        print("Worker failed to connect or crashed:")
        traceback.print_exc()

async def main():
    """Uruchamia test obciążeniowy, przetwarza wyniki i zapisuje je do pliku JSON."""
    print(f"Starting benchmark: {NUM_REQUESTS} requests, {CONCURRENCY} concurrency...")
    queue = asyncio.Queue()
    for _ in range(NUM_REQUESTS):
        queue.put_nowait({"tool_name": "math__calculate", "args": {"expression": "2 + 2"}})
        
    results = []
    
    start_time = time.perf_counter()
    tasks = [asyncio.create_task(worker(queue, results)) for _ in range(CONCURRENCY)]
    await asyncio.gather(*tasks)
    total_time = (time.perf_counter() - start_time) * 1000
    
    latencies = sorted([r["latency_ms"] for r in results if r["success"]])
    
    def percentile(p, lats):
        if not lats: return 0.0
        return lats[int((p / 100.0) * len(lats))]
        
    stats = {
        "total_requests": NUM_REQUESTS,
        "concurrency": CONCURRENCY,
        "total_time_ms": total_time,
        "success_rate": len(latencies) / NUM_REQUESTS if NUM_REQUESTS else 0,
        "p50_latency_ms": percentile(50, latencies),
        "p95_latency_ms": percentile(95, latencies),
        "avg_latency_ms": sum(latencies)/len(latencies) if latencies else 0
    }
    
    os.makedirs("benchmarks", exist_ok=True)
    with open("benchmarks/results.json", "w") as f:
        json.dump(stats, f, indent=4)
        
    print("Benchmark complete. Results:")
    print(json.dumps(stats, indent=2))

if __name__ == "__main__":
    asyncio.run(main())

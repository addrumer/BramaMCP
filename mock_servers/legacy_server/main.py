"""Minimalny serwer MCP napisany bez SDK, obsługujący tylko najstarszą wersję protokołu (2024-11-05).

Służy do sprawdzenia, że brama współpracuje z serwerami o innej implementacji i starszej wersji
protokołu niż jej własna. Komunikaty JSON-RPC są tu obsługiwane ręcznie: jedna linia na stdin
to jedno żądanie, jedna linia na stdout to jedna odpowiedź (transport stdio).

Serwer zna tylko metody z wersji 2024-11-05 (initialize, ping, tools/list, tools/call). Na nowsze,
np. server/discover z wersji 2026-07-28, odpowiada błędem "Method not found" - tak jak starsze
serwery spotykane w praktyce.

Opcja --protocol-version pozwala zgłosić inną wersję (np. nieistniejącą), żeby sprawdzić,
jak brama reaguje na serwer o niezgodnej wersji.
"""
import argparse
import json
import sys

SERVER_INFO = {"name": "Legacy Echo Server", "version": "0.1.0"}

TOOLS = [
    {
        "name": "echo",
        "description": "Zwraca podany tekst bez zmian.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    }
]

METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


def handle(message: dict, protocol_version: str) -> dict | None:
    """Zwraca odpowiedź na żądanie albo None dla powiadomień (bez pola id)."""
    if "id" not in message:
        return None  # np. notifications/initialized
    request_id = message["id"]
    method = message.get("method")
    params = message.get("params") or {}

    if method == "initialize":
        result = {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        if params.get("name") != "echo":
            return error(request_id, INVALID_PARAMS, f"Unknown tool: {params.get('name')}")
        text = (params.get("arguments") or {}).get("text", "")
        result = {"content": [{"type": "text", "text": text}], "isError": False}
    else:
        return error(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def error(request_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def main():
    parser = argparse.ArgumentParser(description="Serwer MCP 2024-11-05 bez SDK (stdio)")
    parser.add_argument("--protocol-version", default="2024-11-05")
    args = parser.parse_args()

    # Strumienie binarne: na Windows tryb tekstowy zamieniałby "\n" na "\r\n"
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        response = handle(json.loads(line), args.protocol_version)
        if response is not None:
            sys.stdout.buffer.write(json.dumps(response).encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()

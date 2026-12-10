import argparse
from mcp.server.mcpserver import MCPServer

# Mock serwera pogodowego MCP udostępniany przez wybrany transport (SSE, Streamable HTTP lub stdio)
mcp = MCPServer("Weather Server")

@mcp.tool()
def get_weather(city: str) -> str:
    """Zwraca przykładowe dane pogodowe dla podanego miasta."""
    return f"Słonecznie, 20°C w {city}"

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8001, help="Port serwera (transporty sieciowe)")
    parser.add_argument(
        "--transport",
        choices=["sse", "streamable-http", "stdio"],
        default="sse",
        help="Wariant transportu MCP, przez który serwer jest udostępniany",
    )
    args = parser.parse_args()

    if args.transport == "stdio":
        # stdio: serwer rozmawia przez stdin/stdout procesu, który go uruchomił (np. bramy)
        mcp.run(transport="stdio")
    else:
        # sse: endpoint /sse, streamable-http: endpoint /mcp
        mcp.run(transport=args.transport, host="0.0.0.0", port=args.port)

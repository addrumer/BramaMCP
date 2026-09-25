import argparse
from mcp.server.mcpserver import MCPServer

# Mock serwera pogodowego MCP komunikujący się za pośrednictwem transportu SSE
mcp = MCPServer("Weather Server")

@mcp.tool()
def get_weather(city: str) -> str:
    """Zwraca przykładowe dane pogodowe dla podanego miasta."""
    return f"Słonecznie, 20°C w {city}"

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8001, help="Port serwera SSE")
    args = parser.parse_args()
    
    mcp.run(transport="sse", host="0.0.0.0", port=args.port)

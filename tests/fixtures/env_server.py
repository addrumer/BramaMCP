"""Serwer MCP do testu izolacji serwerów stdio.

Narzędzie env_names zwraca nazwy (bez wartości) zmiennych środowiskowych, które widzi proces serwera
uruchomionego przez bramę. Używany w tests/test_transports.py.
"""
import os

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("Env Server")


@mcp.tool()
def env_names() -> str:
    """Nazwy zmiennych środowiskowych procesu serwera, po jednej w wierszu."""
    return "\n".join(sorted(os.environ))


if __name__ == "__main__":
    mcp.run(transport="stdio")

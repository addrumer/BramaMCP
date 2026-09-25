from typing import Dict, Optional
from gateway.config import ServerConfig

# Rejestr serwerów MCP przechowywany w pamięci operacyjnej bramy
class ServerRegistry:
    def __init__(self):
        self._servers: Dict[str, ServerConfig] = {}

    def load_from_config(self, config_dict: Dict[str, ServerConfig]):
        """Ładuje wstępną konfigurację serwerów ze słownika."""
        self._servers = config_dict.copy()

    def add_server(self, name: str, config: ServerConfig):
        """Rejestruje nowy serwer backendowy w pamięci bramy."""
        self._servers[name] = config

    def remove_server(self, name: str):
        """Usuwa serwer z rejestru na podstawie jego nazwy."""
        if name in self._servers:
            del self._servers[name]

    def get_server(self, name: str) -> Optional[ServerConfig]:
        """Zwraca konfigurację konkretnego serwera na podstawie nazwy."""
        return self._servers.get(name)
        
    def get_all_servers(self) -> Dict[str, ServerConfig]:
        """Zwraca słownik wszystkich aktualnie zarejestrowanych serwerów."""
        return self._servers

# Globalna instancja rejestru współdzielona w ramach aplikacji
registry = ServerRegistry()

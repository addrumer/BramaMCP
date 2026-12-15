import os
import re
from typing import Dict, List, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Dozwolone nazwy serwerów: litery, cyfry, '-' i pojedyncze '_'.
# Podwójne podkreślenie jest zarezerwowane jako separator prefiksu ({serwer}__{narzędzie}),
# więc nazwa serwera nie może go zawierać - inaczej routing wywołań by się rozjechał.
SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9-]+(_[A-Za-z0-9-]+)*$")

# Obsługiwane warianty transportu MCP do serwerów podrzędnych.
Transport = Literal["sse", "streamable_http", "stdio"]

# Sposób uzgadniania wersji protokołu MCP z serwerem (szczegóły w gateway/transports.py):
# "auto" - najnowsza wersja obsługiwana przez obie strony (server/discover, a gdy serwer go nie zna - initialize),
# "legacy" - tylko initialize, czyli najwyżej wersja 2025-11-25 (dla serwerów źle reagujących na server/discover).
ProtocolMode = Literal["auto", "legacy"]


def validate_server_name(name: str) -> str:
    """Sprawdza, czy nazwa serwera nadaje się na prefiks narzędzi."""
    if not SERVER_NAME_PATTERN.match(name):
        raise ValueError(
            f"Niepoprawna nazwa serwera '{name}': dozwolone są litery, cyfry, '-' i pojedyncze '_' "
            "(podwójne '__' jest separatorem prefiksu narzędzi)."
        )
    return name


# Konfiguracja pojedynczego serwera backendowego MCP.
# Pole `transport` decyduje, w jaki sposób brama łączy się z serwerem - dzięki temu dodanie
# serwera o innej implementacji wymaga wyłącznie wpisu w konfiguracji, bez zmian w kodzie bramy.
class ServerConfig(BaseModel):
    # Literówka w nazwie pola (np. "comand") ma być błędem, a nie cicho ignorowanym wpisem
    model_config = ConfigDict(extra="forbid")

    # Domyślnie "sse" - zgodność wsteczna z konfiguracjami zawierającymi tylko `url`
    transport: Transport = "sse"
    protocol: ProtocolMode = "auto"

    # Transporty sieciowe (sse, streamable_http)
    url: Optional[str] = None
    headers: Dict[str, str] = Field(default_factory=dict)

    # Transport stdio - brama uruchamia serwer jako proces potomny i rozmawia przez stdin/stdout
    command: Optional[str] = None
    args: List[str] = Field(default_factory=list)
    env: Optional[Dict[str, str]] = None
    cwd: Optional[str] = None

    @model_validator(mode="after")
    def check_transport_fields(self) -> "ServerConfig":
        """Pilnuje, by każdy transport miał komplet wymaganych pól i nie miał pól obcych."""
        if self.transport in ("sse", "streamable_http"):
            if not self.url:
                raise ValueError(f"Transport '{self.transport}' wymaga pola 'url'.")
            if self.command or self.args or self.env or self.cwd:
                raise ValueError("Pola 'command', 'args', 'env' i 'cwd' dotyczą tylko transportu 'stdio'.")
        elif self.transport == "stdio":
            if not self.command:
                raise ValueError("Transport 'stdio' wymaga pola 'command'.")
            if self.url or self.headers:
                raise ValueError("Pola 'url' i 'headers' nie dotyczą transportu 'stdio'.")
        return self


# Limit liczby żądań klienta: najwyżej `calls` żądań w ciągu `period` sekund.
# frozen=True - limit jest niezmienny po wczytaniu konfiguracji.
class RateLimitConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    calls: int = Field(gt=0)
    period: float = Field(gt=0)


# Konfiguracja klienta MCP (asystenta AI) i jego uprawnień.
class ClientConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Nazwa zmiennej środowiskowej z kluczem klienta. Sam klucz nie trafia do pliku
    # konfiguracyjnego, dzięki czemu plik można bezpiecznie trzymać w repozytorium.
    key_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")

    # Wzorce nazw narzędzi, do których klient ma dostęp, np. "weather__*" albo "math__calculate".
    # Pusta lista = brak dostępu do jakiegokolwiek narzędzia (zasada najmniejszych uprawnień).
    allowed_tools: List[str] = Field(default_factory=list)

    # Opcjonalny limit żądań (tools/list i tools/call). Brak = bez limitu.
    rate_limit: Optional[RateLimitConfig] = None

    @field_validator("allowed_tools")
    @classmethod
    def check_patterns(cls, patterns: List[str]) -> List[str]:
        for pattern in patterns:
            if not pattern.strip():
                raise ValueError("Wzorzec narzędzia w 'allowed_tools' nie może być pusty.")
        return patterns


CLIENT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


class GatewayConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    servers: Dict[str, ServerConfig] = Field(default_factory=dict)
    clients: Dict[str, ClientConfig] = Field(default_factory=dict)

    @field_validator("servers")
    @classmethod
    def check_server_names(cls, servers: Dict[str, ServerConfig]) -> Dict[str, ServerConfig]:
        for name in servers:
            validate_server_name(name)
        return servers

    @field_validator("clients")
    @classmethod
    def check_client_names(cls, clients: Dict[str, ClientConfig]) -> Dict[str, ClientConfig]:
        for name in clients:
            if not CLIENT_NAME_PATTERN.match(name):
                raise ValueError(f"Niepoprawna nazwa klienta '{name}': dozwolone są litery, cyfry, '-' i '_'.")
        return clients


def load_config(config_path: str = "config.yaml") -> GatewayConfig:
    """Wczytuje konfigurację serwerów bramy z pliku YAML lub zmiennej środowiskowej."""
    # Ścieżka może zostać nadpisana przez zmienną środowiskową (używane m.in. w kontenerze Docker)
    config_path = os.getenv("GATEWAY_CONFIG_PATH", config_path)
    if not os.path.exists(config_path):
        return GatewayConfig(servers={})

    with open(config_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    return GatewayConfig(**data)

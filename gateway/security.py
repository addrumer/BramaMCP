import hmac
import os
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Optional, Tuple

from gateway.config import GatewayConfig, RateLimitConfig

# Moduł kontroli dostępu bramy.
#
# Brama rozróżnia dwie role:
#   - klient MCP (asystent AI) - każdy ma własny klucz i własną listę dozwolonych narzędzi
#     (sekcja `clients` w pliku konfiguracyjnym),
#   - administrator - klucz GATEWAY_ADMIN_KEY, dostęp do API zarządczego (/api/servers, /api/metrics).
#
# Zasada najmniejszych uprawnień (Least Privilege): klient widzi i może wywołać wyłącznie
# narzędzia pasujące do jego wzorców. Domyślnie nie ma dostępu do niczego.
# Same klucze nigdy nie są zapisywane w pliku konfiguracyjnym - konfiguracja wskazuje tylko
# nazwę zmiennej środowiskowej, w której klucz się znajduje.


def keys_match(provided: str, expected: str) -> bool:
    """Porównuje klucze w stałym czasie (ochrona przed atakiem czasowym).

    Zwykłe `==` kończy porównanie na pierwszym różniącym się znaku, więc mierząc czas
    odpowiedzi można by odgadywać klucz znak po znaku. hmac.compare_digest zawsze
    porównuje całość.
    """
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


@dataclass(frozen=True)
class Client:
    """Uwierzytelniony klient MCP (asystent AI) i jego uprawnienia."""
    name: str
    key: str
    allowed_tools: Tuple[str, ...]
    rate_limit: Optional[RateLimitConfig] = None

    def can_use(self, tool_name: str) -> bool:
        """Czy klient ma prawo do narzędzia o podanej (prefiksowanej) nazwie, np. 'weather__get_weather'.

        Wzorce działają jak w powłoce: '*' oznacza dowolny ciąg znaków,
        więc 'weather__*' obejmuje wszystkie narzędzia serwera weather, a '*' - wszystkie narzędzia.
        """
        return any(fnmatchcase(tool_name, pattern) for pattern in self.allowed_tools)

    def __repr__(self) -> str:
        # Klucz nie może trafić do logów ani komunikatów błędów
        return f"Client(name={self.name!r}, allowed_tools={self.allowed_tools!r}, rate_limit={self.rate_limit!r})"


@dataclass(frozen=True)
class AccessControl:
    """Komplet danych uwierzytelniających bramy: klucz administratora i klienci MCP."""
    admin_key: str
    clients: Tuple[Client, ...]

    def authenticate_client(self, provided_key: str) -> Optional[Client]:
        """Zwraca klienta, do którego należy klucz, albo None dla nieznanego klucza.

        Sprawdzamy wszystkie klucze (bez przerywania pętli), żeby czas odpowiedzi
        nie zdradzał, który klient został dopasowany.
        """
        found = None
        for client in self.clients:
            if keys_match(provided_key, client.key):
                found = client
        return found

    def is_admin(self, provided_key: str) -> bool:
        return keys_match(provided_key, self.admin_key)


def _read_key(env_name: str) -> str:
    value = os.environ.get(env_name, "").strip()
    if not value:
        raise RuntimeError(
            f"Brak wymaganej zmiennej środowiskowej {env_name}. "
            "Ustaw ją (np. w pliku .env, wzór w .env.example) przed uruchomieniem bramy."
        )
    return value


def load_access_control(config: GatewayConfig) -> AccessControl:
    """Wczytuje klucz administratora i klucze klientów ze zmiennych środowiskowych.

    Celowo nie ma wartości domyślnych zapisanych w kodzie - brama z niepełną konfiguracją
    odmawia startu, zamiast działać z publicznie znanym hasłem albo bez kontroli dostępu.
    """
    admin_key = _read_key("GATEWAY_ADMIN_KEY")

    if not config.clients:
        raise RuntimeError(
            "Brak klientów w sekcji 'clients' pliku konfiguracyjnego - nikt nie mógłby korzystać z bramy."
        )

    clients = tuple(
        Client(
            name=name,
            key=_read_key(client.key_env),
            allowed_tools=tuple(client.allowed_tools),
            rate_limit=client.rate_limit,
        )
        for name, client in config.clients.items()
    )

    # Każdy klucz musi jednoznacznie wskazywać jedną tożsamość
    all_keys = [("GATEWAY_ADMIN_KEY", admin_key)] + [(f"klienta '{c.name}'", c.key) for c in clients]
    for i, (first_name, first_key) in enumerate(all_keys):
        for second_name, second_key in all_keys[i + 1:]:
            if keys_match(first_key, second_key):
                raise RuntimeError(f"Klucze {first_name} i {second_name} muszą być różne.")

    return AccessControl(admin_key=admin_key, clients=clients)


# Klucz, pod którym middleware autoryzacyjny zapisuje uwierzytelnionego klienta w scope żądania ASGI
CLIENT_SCOPE_KEY = "gateway.client"


def client_from_context(context) -> Optional[Client]:
    """Odczytuje klienta z kontekstu żądania MCP przekazywanego handlerom (router.py).

    SDK MCP udostępnia w kontekście obiekt żądania HTTP (context.request), którego scope
    uzupełnił wcześniej middleware autoryzacyjny. Brak klienta oznacza brak uprawnień.
    """
    request = getattr(context, "request", None)
    scope = getattr(request, "scope", None) or {}
    client = scope.get(CLIENT_SCOPE_KEY)
    return client if isinstance(client, Client) else None

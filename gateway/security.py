import hmac
import os
from dataclasses import dataclass

# Moduł odpowiedzialny za klucze dostępowe bramy.
# Brama rozróżnia dwie role:
#   - klient MCP (asystent AI) - używa GATEWAY_API_KEY do połączeń /sse i /messages,
#   - administrator - używa GATEWAY_ADMIN_KEY do API zarządczego (/api/servers, /api/metrics).
# Rozdzielenie kluczy sprawia, że asystent AI nie może np. zarejestrować nowego serwera.


@dataclass(frozen=True)
class ApiKeys:
    client_key: str
    admin_key: str


def load_api_keys() -> ApiKeys:
    """Wczytuje klucze ze zmiennych środowiskowych.

    Celowo nie ma wartości domyślnych zapisanych w kodzie - brama bez skonfigurowanych
    kluczy odmawia startu, zamiast działać z publicznie znanym hasłem.
    """
    client_key = os.environ.get("GATEWAY_API_KEY", "").strip()
    admin_key = os.environ.get("GATEWAY_ADMIN_KEY", "").strip()

    missing = [name for name, value in (("GATEWAY_API_KEY", client_key), ("GATEWAY_ADMIN_KEY", admin_key)) if not value]
    if missing:
        raise RuntimeError(
            f"Brak wymaganych zmiennych środowiskowych: {', '.join(missing)}. "
            "Ustaw je (np. w pliku .env, wzór w .env.example) przed uruchomieniem bramy."
        )
    if hmac.compare_digest(client_key.encode(), admin_key.encode()):
        raise RuntimeError("GATEWAY_API_KEY i GATEWAY_ADMIN_KEY muszą być różne.")

    return ApiKeys(client_key=client_key, admin_key=admin_key)


def keys_match(provided: str, expected: str) -> bool:
    """Porównuje klucze w stałym czasie (ochrona przed atakiem czasowym).

    Zwykłe `==` kończy porównanie na pierwszym różniącym się znaku, więc mierząc czas
    odpowiedzi można by odgadywać klucz znak po znaku. hmac.compare_digest zawsze
    porównuje całość.
    """
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))

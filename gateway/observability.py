import json
import logging
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

# Obserwowalność bramy: strukturalne logi zdarzeń (JSON, jedna linia = jedno zdarzenie)
# oraz maskowanie danych wrażliwych przed zapisem do logu.
#
# Format JSON można bezpośrednio wczytać do narzędzi analizy logów (np. Loki, Elasticsearch,
# CloudWatch) i filtrować po polach, np. wszystkie odmowy dostępu danego klienta.

logger = logging.getLogger("gateway")


# --- Maskowanie danych wrażliwych ---

# Fragmenty nazw pól, których wartości nigdy nie trafiają do logu.
# Nazwy porównujemy po sprowadzeniu do małych liter i usunięciu '_' i '-',
# więc "api_key", "apiKey" i "API-KEY" są traktowane tak samo.
SENSITIVE_KEY_PARTS = (
    "password", "passwd", "secret", "token", "apikey", "authorization",
    "credential", "privatekey", "cookie", "session", "creditcard", "cardnumber", "cvv",
)
SENSITIVE_EXACT_KEYS = ("pwd", "pin", "pesel")

# Wzorce wrażliwych wartości wykrywane także w polach o niewinnych nazwach
SENSITIVE_VALUE_PATTERNS = (
    (re.compile(r"(?i)\bbearer\s+\S+"), "Bearer ***"),                              # tokeny w nagłówkach
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), "<jwt>"),                          # tokeny JWT
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "<email>"),                         # adresy e-mail
)

MASK = "***"
MAX_STRING_LENGTH = 200   # dłuższe teksty są obcinane (np. całe dokumenty przekazane narzędziu)
MAX_DEPTH = 5             # głębiej zagnieżdżone struktury nie są rozwijane


def is_sensitive_key(key: str) -> bool:
    normalized = key.lower().replace("_", "").replace("-", "")
    return normalized in SENSITIVE_EXACT_KEYS or any(part in normalized for part in SENSITIVE_KEY_PARTS)


def mask_payload(value: Any, depth: int = 0) -> Any:
    """Zwraca kopię danych bezpieczną do zapisania w logu.

    - wartości pól o wrażliwych nazwach (hasła, tokeny, klucze...) są zastępowane przez '***',
    - tokeny i adresy e-mail są wycinane także z treści innych pól,
    - długie teksty są obcinane, a zbyt głęboko zagnieżdżone struktury pomijane.
    """
    if depth > MAX_DEPTH:
        return "<...>"
    if isinstance(value, dict):
        return {
            key: MASK if is_sensitive_key(str(key)) else mask_payload(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [mask_payload(item, depth + 1) for item in value]
    if isinstance(value, str):
        for pattern, replacement in SENSITIVE_VALUE_PATTERNS:
            value = pattern.sub(replacement, value)
        if len(value) > MAX_STRING_LENGTH:
            value = f"{value[:MAX_STRING_LENGTH]}...(+{len(value) - MAX_STRING_LENGTH} znaków)"
        return value
    return value


# --- Logi strukturalne ---

def new_request_id() -> str:
    """Krótki identyfikator żądania - łączy wpis w logu z komunikatem błędu, który dostał klient."""
    return uuid.uuid4().hex[:12]


class JsonFormatter(logging.Formatter):
    """Zapisuje każdy wpis logu jako jeden obiekt JSON w jednej linii."""

    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        data.update(getattr(record, "fields", {}))
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)


def log_event(level: int, event: str, exc_info: "bool | BaseException | None" = None, **fields: Any) -> None:
    """Zapisuje zdarzenie z polami, np. log_event(logging.INFO, "tool_call", client="bot", status="ok").

    exc_info: True (bieżący wyjątek w bloku except) albo obiekt wyjątku - dołącza ślad stosu.
    """
    logger.log(level, event, exc_info=exc_info, extra={"fields": fields})


def setup_logging() -> None:
    """Kieruje logi bramy na standardowe wyjście w formacie JSON.

    Poziom szczegółowości ustawia zmienna GATEWAY_LOG_LEVEL (domyślnie INFO).
    Wywoływane przy starcie aplikacji; wielokrotne wywołanie nie duplikuje wpisów.
    """
    if any(isinstance(h.formatter, JsonFormatter) for h in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(os.environ.get("GATEWAY_LOG_LEVEL", "INFO").upper())
    # Wpisy bramy nie są dodatkowo przekazywane do loggera głównego (uniknięcie duplikatów)
    logger.propagate = False

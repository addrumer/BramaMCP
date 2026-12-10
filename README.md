# Brama MCP (MCP Gateway)

Ten projekt dostarcza wydajną, wielodostępną bramę (proxy) dla serwerów korzystających z Model Context Protocol (MCP). Brama pozwala na podłączenie wielu różnych serwerów pod jeden główny endpoint (SSE), zapobiega konfliktom w nazewnictwie narzędzi (poprzez prefixy) i centralizuje analizę telemetryczną dla systemów wieloagentowych (AI).

Projekt zrealizowany w ramach części praktycznej Pracy Inżynierskiej.

## Wymagania
- Docker & Docker Compose
- Python 3.11+ (dla testów i dewelopmentu)

## Uruchomienie Środowiska (Docker)

Brama wymaga dwóch kluczy dostępowych i bez nich nie wystartuje:
- `GATEWAY_API_KEY` – klucz klientów MCP (asystentów AI), używany przy połączeniach `/sse` i `/messages`,
- `GATEWAY_ADMIN_KEY` – klucz administratora, używany przy API zarządczym `/api/servers` i `/api/metrics`. Musi być inny niż klucz klienta.

Skopiuj plik `.env.example` do `.env` i wpisz w nim własne, losowe wartości (plik `.env` nie trafia do repozytorium). Losowy klucz można wygenerować poleceniem:
```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Aby zbudować i uruchomić całe środowisko (brama + 2 mockowe serwery) w wyizolowanych kontenerach, użyj polecenia:
```bash
docker compose up --build
```
Brama będzie nasłuchiwać na maszynie hosta pod adresem: `http://localhost:8000/sse`

Każde zapytanie wymaga nagłówka `Authorization: Bearer <klucz>`: klienci MCP używają `GATEWAY_API_KEY`, a API zarządcze `GATEWAY_ADMIN_KEY`.

## Zarejestrowane Narzędzia (Mock Servers)
Obecnie w dockerowej konfiguracji (`config-docker.yaml`) wpięte są dwa proste serwery mockowe obrazujące ideę działania:
- **weather** -> narzędzie agregowane przez bramę jako: `weather__get_weather(city: str)`
- **math** -> narzędzie agregowane przez bramę jako: `math__calculate(expression: str)`

Nowe serwery w locie można dodawać wykorzystując zabezpieczony endpoint API: `POST /api/servers`.

## Testy Jednostkowe (Pytest)

Aby uruchomić testy integracyjne i routingu z użyciem asynchronicznego klienta TestClient:
1. Zainstaluj środowisko `pip install -r requirements.txt`
2. Wywołaj komendę:
```bash
pytest -v
```
Testy same ustawiają testowe klucze (`tests/conftest.py`), więc nie potrzebują pliku `.env`.

## Analiza Wydajności i Benchmarki

Projekt zawiera skrypty mierzące narzut opóźnień (latency), które posłużyły do analizy badawczej. Aby wykonać load test (przy włączonych kontenerach):
```bash
python benchmarks/load_test.py
```
Skrypt wymaga zmiennej `GATEWAY_API_KEY` z tym samym kluczem klienta, którego używa brama. Skrypt generuje plik `results.json`.
Aby sporządzić wykres (do np. pracy dyplomowej) z użyciem matplotlib, wpisz:
```bash
python benchmarks/generate_plots.py
```
Plik zostanie zapisany jako `benchmarks/latency_chart.png`.

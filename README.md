# Brama MCP (MCP Gateway)

Ten projekt dostarcza wydajną, wielodostępną bramę (proxy) dla serwerów korzystających z Model Context Protocol (MCP). Brama pozwala na podłączenie wielu różnych serwerów pod jeden główny endpoint (SSE), zapobiega konfliktom w nazewnictwie narzędzi (poprzez prefixy) i centralizuje analizę telemetryczną dla systemów wieloagentowych (AI).

Projekt zrealizowany w ramach części praktycznej Pracy Inżynierskiej.

## Wymagania
- Docker & Docker Compose
- Python 3.11+ (dla testów i dewelopmentu)

## Uruchomienie Środowiska (Docker)

Aby zbudować i uruchomić całe środowisko (brama + 2 mockowe serwery) w wyizolowanych kontenerach, użyj polecenia:
```bash
docker compose up --build
```
Brama będzie nasłuchiwać na maszynie hosta pod adresem: `http://localhost:8000/sse`

Pamiętaj o uwierzytelnieniu zapytań! W domyślnej konfiguracji wymagane jest przekazanie nagłówka: `Authorization: Bearer dev-secret-key`.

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

## Analiza Wydajności i Benchmarki

Projekt zawiera skrypty mierzące narzut opóźnień (latency), które posłużyły do analizy badawczej. Aby wykonać load test (przy włączonych kontenerach):
```bash
python benchmarks/load_test.py
```
Skrypt generuje plik `results.json`.
Aby sporządzić wykres (do np. pracy dyplomowej) z użyciem matplotlib, wpisz:
```bash
python benchmarks/generate_plots.py
```
Plik zostanie zapisany jako `benchmarks/latency_chart.png`.

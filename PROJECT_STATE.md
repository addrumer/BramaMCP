# Projekt: Brama agregująca dostęp do wielu serwerów narzędzi dla asystentów AI (MCP gateway)

## Aktualny stan
- Zainicjowano strukturę katalogów projektu (gateway, mock_servers, tests).
- Zdefiniowano `requirements.txt` oraz `.gitignore`.
- Utworzono początkowy plik `docker-compose.yml`.
- Utworzono podstawową aplikację FastAPI z endpointem `/health` w `gateway/main.py`.
- Zaimplementowano mockowe serwery narzędzi z użyciem `mcp.server.mcpserver.MCPServer`:
  - `weather_server` (port 8001, transport SSE, narzędzie `get_weather`)
  - `math_server` (port 8002, transport SSE, narzędzie `calculate`)
- Zaimplementowano ładowanie konfiguracji dla bramy (z obsługą YAML) w `gateway/config.py`.
- Zaimplementowano rejestr serwerów backendowych w `gateway/registry.py`.
- **ETAP 2**: W `gateway/main.py` dodano `if __name__ == "__main__":` aby móc uruchamiać serwer bezpośrednio (uvicorn). Zastąpiono też API z FastAPI na rzecz natywnych starlette'owych `add_route` aby poprawnie obsługiwały SSE, bez błędów ASGI.
- **ETAP 2**: Zaimplementowano logikę agregacji narzędzi i wywołań w `gateway/router.py`. Funkcja asynchronicznie parsuje dostępne narzędzia, scala w jedną listę z użyciem formatu nazewnictwa z prefiksami serwerów (`{serwer}__{narzędzie}`).
- **ETAP 2**: Zaimplementowano routing wywołań `tools/call`. Brama odpytuje konkretny backend z pominięciem prefiksu, i przesyła JSON-RPC do klienta.
- **ETAP 2**: Przygotowano testy integracyjne, które z użyciem mockowania (w pamięci) udowadniają poprawne modyfikowanie i scalanie zapytań (pytest `test_routing.py`).

- **ETAP 3**: Utworzono pliki `Dockerfile` dla bramy i każdego z serwerów.
- **ETAP 3**: Skonfigurowano `docker-compose.yml` posiadający własną sieć `mcp-network`, łączący kontenery ze sobą po lokalnych nazwach domenowych.
- **ETAP 3**: Utworzono osobną konfigurację dockerową `config-docker.yaml` do przekierowywania zapytań z użyciem wbudowanego DNS.
- **ETAP 3**: Dodano instrukcję uruchamiania stosu w `README.md`.

- **ETAP 4**: Dodano uwierzytelnianie Bearer Token do połączeń MCP (`/sse`, `/messages`) oraz punktów administracyjnych (`/api/servers`). Konfigurowalne za pomocą zmiennej `GATEWAY_API_KEY`.
- **ETAP 4**: Dodano endpointy administracyjne do podglądu (GET) i dodawania (POST) serwerów w rejestrze bez potrzeby restartu bramy.
- **ETAP 4**: Wprowadzono odporność na awarie (timeout 5s i izolacja wyjątków per serwer) podczas agregacji narzędzi w locie (`tools/list`).
- **ETAP 4**: Zaktualizowano testy i dodano nowe do weryfikacji API administracyjnego.

- **ETAP 5**: Dodano zbieranie metryk (`metrics.py`), mierzących czasy przetwarzania (latency) na endpointach narzędziowych. 
- **ETAP 5**: Udostępniono chroniony endpoint API w postaci `GET /api/metrics` na potrzeby monitoringu bramy.
- **ETAP 5**: Stworzono asynchroniczny skrypt load testowy `benchmarks/load_test.py` mierzący narzuty czasowe podczas pracy z wieloma połączeniami równoległymi oraz eksportujący logi do `results.json`.
- **ETAP 5**: Opracowano skrypt `benchmarks/generate_plots.py` do generowania estetycznych wykresów metryk (Średnia, p50, p95) za pomocą biblioteki matplotlib na potrzeby raportowania w pracy inżynierskiej. Wykres zapisywany jest jako wysokiej jakości plik PNG (`latency_chart.png`).
- **ETAP ZAKOŃCZENIOWY**: Sporządzono pełne podsumowanie architektury `docs/architecture_summary.md` oraz sfinalizowano dokumentację.

## Status Projektu: ZAKOŃCZONY 🚀
Część praktyczna projektu inżynierskiego została w pełni zrealizowana. Brama MCP wspiera autoryzację, dynamiczny rejestr usług, pełną konteneryzację, system testów wydajnościowych oraz posiada udokumentowane decyzje architektoniczne. Kod źródłowy gotowy do obrony.

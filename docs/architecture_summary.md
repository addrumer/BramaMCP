# Podsumowanie Architektury (Brama MCP)

## 1. Routing Prefiksowy i Agregacja (Namespacing)
Brama MCP (Gateway) agreguje narzędzia z wielu niezależnych serwerów podrzędnych w jeden spójny schemat. Aby uniknąć konfliktów nazw (np. dwa różne serwery eksponujące narzędzie `get_data`), wdrożono bezstanowy routing prefiksowy. 
- Podczas zapytania `tools/list`, brama w locie dokleja do nazwy każdego zgłoszonego narzędzia prefiks w formacie `{nazwa_serwera}__{nazwa_narzedzia}`.
- Podczas wywołania `tools/call`, brama parsuje otrzymaną nazwę, błyskawicznie identyfikuje docelowy serwer na podstawie prefiksu, usuwa go z zapytania i przesyła czyste żądanie JSON-RPC do przypisanego z rejestru węzła.

## 2. Obsługa Transportu (SSE & ASGI)
Rozwiązanie bazuje na wydajnym i asynchronicznym frameworku FastAPI/Starlette, jednak natywna obsługa Model Context Protocol wymusiła specjalistyczne podejście do warstwy transportowej:
- Komunikacja z klientami (asystentami AI) odbywa się poprzez transport HTTP z użyciem Server-Sent Events (SSE). 
- Brama eksponuje endpointy `/sse` oraz `/messages` jako natywne aplikacje w standardzie ASGI (`app.mount`). Pozwoliło to na ominięcie rygorystycznego cyklu życia typowego zapytania REST w FastAPI i zachowanie niskopoziomowej integracji z oficjalnym SDK `mcp`. Rozwiązuje to klasyczny problem ucinania sesji i wymuszania odpowiedzi `Response` przez framework. Zadbano również o odpowiednie mapowanie parametru `scope["root_path"]`, aby zachować prawidłowe informowanie klientów o adresach endpointów do komunikacji dwukierunkowej.

## 3. Mechanizmy Odporności (Fault Tolerance)
Brama funkcjonuje jako centralny, stabilny pośrednik (proxy), który nie może ulegać awariom z powodu dysfunkcji pojedynczych serwerów podrzędnych.
- **Izolacja wyjątków:** Każdy serwer z rejestru odpytywany jest asynchronicznie (`asyncio.gather`). Wszelkie błędy komunikacji z niedostępnymi backendami są łapane, a narzędzia pomijane w odpowiedzi głównej, zamiast skutkować błędem HTTP 500 dla całej żądanej listy `tools/list`.
- **Limity czasowe (Timeouts):** Do kluczowych połączeń sieciowych (np. nawiązanie nowej podsesji przez `session.initialize()`, realizowanie akcji przez `call_tool()`) zaimplementowano twarde blokady czasowe (tzw. guardy) za pomocą `asyncio.timeout()`. Chroni to proces bramy przed całkowitym zablokowaniem event loopa w przypadku tzw. "hanging sockets".

## 4. Model Uwierzytelniania i Bezpieczeństwo
Dostęp do potężnych narzędzi za pośrednictwem bramy, jak i do jej konfiguracji administracyjnej, podlega autoryzacji:
- Wprowadzono autorską warstwę `auth_middleware` sprawdzającą nagłówek `Authorization: Bearer <TOKEN>` na poziomie strumieni danych ASGI (przed przekazaniem pakietów protokołu wyżej do SDK MCP).
- Złoty klucz autoryzacyjny (`GATEWAY_API_KEY`) konfigurowany jest przez pliki `.env` bądź zmienne środowiskowe dockera, zapobiegając dostępowi osób trzecich z zewnątrz.
- Interfejsy zarządcze, takie jak podgląd obciążenia `GET /api/metrics` czy dynamiczne mapowanie nowych węzłów `POST /api/servers`, bazują na konwencjonalnym schemacie `HTTPBearer` zabezpieczającym router FastAPI (`Depends`).

## 5. Zbieranie Metryk i Analiza Wydajności
Dla celu zweryfikowania minimalnego narzutu nakładanego przez bramę w środowiskach kontenerowych, zrealizowano zintegrowany mechanizm badawczy:
- Równoległe badanie obciążeniowe oparte na kolejkach `asyncio.Queue` i podprocesach workera (`benchmarks/load_test.py`), symulujące jednoczesne działanie wielu asystentów LLM w architekturze wieloagentowej.
- Wbudowany w pamięć bramy rejestrator metryk (`MetricsRegistry`), logujący na żywo przebieg transakcji narzędziowych, błędy i obliczający matematyczne percentyle `p50`, `p95` (latency). 
- Moduł analityczny `benchmarks/generate_plots.py` integrujący się z bliblioteką `matplotlib` w celu kreślenia graficznych reprezentacji wyników (słupki dystrybucji) dostosowanych do druku akademickiego (300 DPI, wektorowa siatka).

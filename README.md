# Brama MCP (MCP Gateway)

Ten projekt dostarcza wydajną, wielodostępną bramę (proxy) dla serwerów korzystających z Model Context Protocol (MCP). Brama pozwala na podłączenie wielu różnych serwerów pod jeden główny endpoint (Streamable HTTP albo SSE), zapobiega konfliktom w nazewnictwie narzędzi (poprzez prefixy) i centralizuje analizę telemetryczną dla systemów wieloagentowych (AI).

Projekt zrealizowany w ramach części praktycznej Pracy Inżynierskiej.

## Wymagania
- Docker & Docker Compose
- Python 3.11+ (dla testów i dewelopmentu)

## Uruchomienie Środowiska (Docker)

Brama wymaga kluczy dostępowych i bez nich nie wystartuje:
- `GATEWAY_ADMIN_KEY` – klucz administratora, używany przy API zarządczym `/api/servers` i `/api/metrics`,
- klucz każdego klienta MCP (asystenta AI) zdefiniowanego w sekcji `clients` pliku konfiguracyjnego – w konfiguracji demonstracyjnej `GATEWAY_API_KEY` i `GATEWAY_WEATHER_BOT_KEY`.

Wszystkie klucze muszą być różne. Skopiuj plik `.env.example` do `.env` i wpisz w nim własne, losowe wartości (plik `.env` nie trafia do repozytorium). Losowy klucz można wygenerować poleceniem:
```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Aby zbudować i uruchomić całe środowisko (brama i dwa serwery testowe, każde w osobnym kontenerze; trzeci serwer brama uruchamia sama przez stdio), użyj polecenia:
```bash
docker compose up --build
```
Brama będzie nasłuchiwać na maszynie hosta pod adresem `http://localhost:8000/mcp` (Streamable HTTP) oraz `http://localhost:8000/sse` (SSE).

Każde zapytanie wymaga nagłówka `Authorization: Bearer <klucz>`: klienci MCP używają własnych kluczy, a API zarządcze `GATEWAY_ADMIN_KEY`.

## Połączenie klienta z bramą

Brama udostępnia klientom MCP (asystentom AI) dwa transporty z tymi samymi narzędziami, uprawnieniami i limitami:

| Endpoint | Transport | Kiedy używać |
|---|---|---|
| `/mcp` | Streamable HTTP (bezstanowy) | domyślnie, aktualny transport protokołu MCP |
| `/sse` (+ `/messages`) | HTTP+SSE | klienci obsługujący tylko starszy transport |

Endpoint `/mcp` działa w trybie **bezstanowym**: brama nie przechowuje sesji klientów, a każde żądanie HTTP jest samodzielnie uwierzytelniane i obsługiwane niezależnie od poprzednich. Odpowiedzi są zwykłym JSON-em. Dzięki temu kolejne żądania jednego klienta mogą trafiać do różnych instancji bramy, więc kilka instancji można postawić za zwykłym load balancerem, bez przyklejania klienta do instancji (sticky sessions). Przy SSE klient jest związany z jedną instancją przez cały czas trwania połączenia.

Brama nie szyfruje połączeń: nasłuchuje przez zwykłe HTTP, a klucze API są przesyłane w nagłówku `Authorization`. Poza komputerem lokalnym trzeba ją więc uruchomić za reverse proxy albo load balancerem z HTTPS (np. nginx, Traefik), który i tak jest potrzebny przy kilku instancjach.

Przykład klienta w Pythonie (SDK MCP):
```python
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {klucz}"}) as http:
    async with streamable_http_client("http://localhost:8000/mcp", http_client=http) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
```

Przy uruchomieniu kilku instancji bramy trzeba pamiętać, że część stanu jest lokalna dla instancji:
- limity żądań (token bucket) są liczone osobno w każdej instancji, więc przy N instancjach klient może wykonać do N razy więcej wywołań (wspólny limit wymagałby zewnętrznego magazynu, np. Redis),
- metryki `/api/metrics` dotyczą jednej instancji,
- serwer dodany przez `POST /api/servers` trafia tylko do instancji, która obsłużyła żądanie, dlatego przy wielu instancjach źródłem prawdy powinien być plik konfiguracyjny,
- każda instancja utrzymuje własne sesje z serwerami MCP (pula sesji), co nie wymaga koordynacji między instancjami.

## Klienci i uprawnienia

Każdy asystent AI łączy się z bramą własnym kluczem i ma własną listę dozwolonych narzędzi (zasada najmniejszych uprawnień). Klientów definiuje sekcja `clients` pliku konfiguracyjnego:

```yaml
clients:
  assistant:
    key_env: GATEWAY_API_KEY          # nazwa zmiennej środowiskowej z kluczem (sam klucz jest w .env)
    allowed_tools: ["*"]              # dostęp do wszystkich narzędzi
  weather_bot:
    key_env: GATEWAY_WEATHER_BOT_KEY
    allowed_tools: ["weather__*"]     # tylko narzędzia serwera weather
```

Wzorce w `allowed_tools` działają jak w powłoce (`*` oznacza dowolny ciąg znaków), np. `weather__*` (cały serwer) albo `math__calculate` (jedno narzędzie). Klient bez pasującego wzorca nie ma dostępu do niczego.

Brama egzekwuje uprawnienia w dwóch miejscach:
- `tools/list` zwraca tylko narzędzia, do których klient ma prawo – pozostałych w ogóle nie widzi,
- `tools/call` sprawdza uprawnienie ponownie przed połączeniem z serwerem, bo klient może wywołać narzędzie po nazwie bez wcześniejszego listowania. Odmowa daje błąd `Access denied to tool: ...`.

Sesja SSE jest powiązana z klientem, który ją otworzył: inny klient nie może wysyłać do niej wiadomości, nawet znając jej identyfikator. Endpoint `/mcp` nie tworzy sesji, więc klucz jest sprawdzany przy każdym żądaniu.

### Limity żądań

Klient może mieć opcjonalny limit żądań:
```yaml
  weather_bot:
    key_env: GATEWAY_WEATHER_BOT_KEY
    allowed_tools: ["weather__*"]
    rate_limit:
      calls: 10      # najwyżej 10 żądań...
      period: 60     # ...w ciągu 60 sekund
```

Limit działa jak kubełek z żetonami (token bucket): klient może wysłać naraz do `calls` żądań, a potem kolejne żetony dosypują się w stałym tempie (`calls` na `period` sekund). Limit obejmuje `tools/list` i `tools/call`, w tym wywołania odrzucone z braku uprawnień. Po przekroczeniu limitu `tools/call` zwraca błąd `Rate limit exceeded, retry in X s`, a `tools/list` błąd protokołu o kodzie `-32029`. Klient bez `rate_limit` nie ma limitu.

Stan limitów jest przechowywany w pamięci procesu bramy, więc przy kilku instancjach za load balancerem każda liczy limit osobno.

## Serwery MCP i transporty

Brama łączy się z serwerami MCP przez trzy warianty transportu. Sposób połączenia z danym serwerem określa wyłącznie wpis w pliku konfiguracyjnym (`config.yaml` lokalnie, `config-docker.yaml` w Dockerze), więc dodanie nowego serwera nie wymaga zmian w kodzie bramy:

```yaml
servers:
  weather:                     # nazwa serwera = prefiks jego narzędzi
    transport: sse             # starszy transport HTTP+SSE
    url: "http://weather-server:8001/sse"
  math:
    transport: streamable_http # aktualny transport Streamable HTTP
    url: "http://math-server:8002/mcp"
    headers:                   # opcjonalne nagłówki, np. token do serwera
      Authorization: "Bearer ..."
  math_local:
    transport: stdio           # brama uruchamia serwer jako proces potomny
    command: python            # "python" = interpreter, którym uruchomiono bramę
    args: ["-m", "mock_servers.math_server.main", "--transport", "stdio"]
```

Nazwa serwera może zawierać litery, cyfry, `-` i pojedyncze `_` (podwójne `__` oddziela prefiks od nazwy narzędzia).

Serwer stdio nie dziedziczy środowiska bramy. Dostaje tylko bezpieczny podzbiór zmiennych systemowych (np. `PATH` i katalog domowy) oraz zmienne podane w polu `env` swojego wpisu. Nie widzi więc kluczy API bramy ani innych jej zmiennych. Zapewnia to SDK MCP, a sprawdza test `test_stdio_server_does_not_see_gateway_secrets`. Proces serwera działa jednak z tymi samymi uprawnieniami systemowymi co brama: ten sam użytkownik, pliki i sieć. Serwer, któremu nie można w pełni zaufać, lepiej uruchomić w osobnym kontenerze i połączyć przez HTTP, tak jak serwery `weather` i `math` w `docker-compose.yml`.

W konfiguracji demonstracyjnej brama udostępnia narzędzia:
- `weather__get_weather(city: str)` – serwer pogodowy przez SSE,
- `math__calculate(expression: str)` – serwer matematyczny przez Streamable HTTP,
- `math_local__calculate(expression: str)` – ten sam serwer matematyczny uruchomiony przez stdio,
- `legacy__echo(text: str)` – serwer napisany ręcznie bez SDK MCP, znający tylko wersję protokołu 2024-11-05 (`mock_servers/legacy_server`), uruchomiony przez stdio.

Serwery testowe można uruchomić ręcznie w dowolnym trybie przełącznikiem `--transport` (`sse`, `streamable-http`, `stdio`), np.:
```bash
python -m mock_servers.weather_server.main --port 8001 --transport sse
python -m mock_servers.math_server.main --port 8002 --transport streamable-http
```

### Wersje protokołu MCP

Protokół MCP ma dwie generacje wersji, a brama (SDK `mcp` 2.2.0) obsługuje obie:

| Wersje | Jak uzgadnia się wersję |
|---|---|
| 2024-11-05, 2025-03-26, 2025-06-18, 2025-11-25 | raz, żądaniem `initialize`: klient proponuje swoją najnowszą wersję, serwer odpowiada nią albo starszą, którą obsługuje |
| 2026-07-28 | bez `initialize`: klient pyta `server/discover` o wersje serwera, a każde żądanie niesie wybraną wersję w swojej kopercie; nie ma metody `ping` |

Brama uzgadnia wersję osobno z każdym serwerem i niezależnie od klientów. Asystent połączony z bramą w wersji 2026-07-28 korzysta więc także z narzędzi serwera, który zna tylko 2024-11-05, a brama przekłada komunikaty między wersjami. Klienci obu generacji mogą łączyć się z bramą zarówno przez `/mcp`, jak i `/sse`.

Uzgadnianie z serwerem wybiera pole `protocol` w konfiguracji serwera:
- `auto` (domyślnie): najpierw `server/discover` z najnowszą wersją. Serwer starszej generacji odpowiada błędem (np. `Method not found`), wtedy brama wykonuje `initialize`. Dodatkowe żądanie przypada raz na sesję, bo sesje są trwałe,
- `legacy`: od razu `initialize` (najwyżej 2025-11-25), dla serwerów, które źle reagują na nieznaną metodę `server/discover`.

Uzgodnioną wersję i implementację serwera (nazwę i wersję, którymi się przedstawił) widać w `GET /api/servers` (pola `protocol_version` i `server_info` w `status`) oraz w zdarzeniu `backend_connected` w logu. Serwer zgłaszający wersję, której brama nie zna, jest odrzucany, a przyczyna trafia do `last_error`, np. `connect failed: RuntimeError: Unsupported protocol version from the server: 2023-01-01`.

Różnice w działaniu bramy między generacjami:
- bezczynna sesja jest sprawdzana pingiem, a w wersji 2026-07-28, bez metody `ping`, zapytaniem `server/discover`,
- w wersji 2026-07-28 serwer musi przy każdym `tools/call` przez Streamable HTTP sprawdzić nagłówki `Mcp-Param-*` względem schematu narzędzia. SDK pobiera ten schemat, wywołując handler `tools/list` bramy, więc każde wywołanie narzędzia przez `/mcp` oznacza też listowanie. Brama obsługuje je z pamięci podręcznej list narzędzi (zob. niżej) i nie liczy go do limitu żądań klienta: limit zużywa samo wywołanie. Takie listowanie rozpoznaje po nagłówku `Mcp-Method: tools/call`, ale tylko na `/mcp` w wersji 2026-07-28, bo tam SDK odrzuca nagłówki niezgodne z treścią żądania. Na `/sse` klient mógłby taki nagłówek podrobić. W logu to listowanie ma poziom `DEBUG` i pole `purpose: "schema_lookup"`,
- w wersji 2026-07-28 żądania przez Streamable HTTP są niezależne od siebie, więc restart serwera jest dla bramy niewidoczny. W starszych wersjach sesja istnieje po stronie serwera i ginie przy restarcie: brama to wykrywa i łączy się ponownie, a wywołanie przerwane restartem kończy się błędem.

### Zarządzanie serwerami w trakcie działania bramy

API administracyjne (klucz `GATEWAY_ADMIN_KEY`) pozwala zmieniać rejestr serwerów bez restartu bramy:

| Żądanie | Działanie |
|---|---|
| `GET /api/servers` | lista serwerów z ostatnim znanym stanem połączenia (bez łączenia się z serwerami) |
| `GET /api/servers?check=true` | jak wyżej, ale brama aktywnie sprawdza wszystkie serwery równolegle: nawiązuje sesję, jeśli jej nie ma, i wysyła ping MCP (najwyżej 5 s) |
| `POST /api/servers` | dodaje serwer albo zmienia konfigurację istniejącego |
| `DELETE /api/servers/{nazwa}` | usuwa serwer i zamyka sesję z nim; jego narzędzia znikają z `tools/list` |

Dodanie serwera:
```bash
curl -X POST http://localhost:8000/api/servers \
  -H "Authorization: Bearer <GATEWAY_ADMIN_KEY>" -H "Content-Type: application/json" \
  -d '{"name": "remote", "transport": "streamable_http", "url": "http://remote:9000/mcp"}'
```
Serwery stdio można dodać wyłącznie w pliku konfiguracyjnym: przez API oznaczałoby to możliwość uruchamiania dowolnych komend na maszynie bramy. Usunąć przez API można każdy serwer. Rejestr nie jest zapisywany na dysku, więc po restarcie bramy obowiązuje znów plik konfiguracyjny.

`GET /api/servers` ukrywa wartości nagłówków i zmiennych środowiskowych, a w polu `status` podaje stan połączenia z każdym serwerem. Przykład z `?check=true`, gdy serwer `weather` nie działa:
```json
{
  "math":    {"transport": "stdio", "command": "python", "...": "...",
              "status": {"state": "connected", "idle_s": 0.0}},
  "weather": {"transport": "sse", "url": "http://127.0.0.1:8001/sse", "...": "...",
              "status": {"state": "disconnected",
                         "last_error": "connect failed: ConnectError: All connection attempts failed",
                         "check_error": "BackendConnectionError: ConnectError: All connection attempts failed"}}
}
```
Możliwe stany: `connected` (sesja otwarta, `idle_s` to czas od ostatniego użycia), `connecting` (trwa nawiązywanie), `disconnected` (połączenie się nie udało albo zostało zerwane, `last_error` podaje przyczynę; następne żądanie spróbuje połączyć się ponownie) i `not_connected` (serwer nie był jeszcze używany, bo sesje otwierane są przy pierwszym użyciu).

### Pamięć podręczna list narzędzi

Brama zapamiętuje listę narzędzi każdego serwera (`gateway/tool_cache.py`), więc `tools/list` nie odpytuje za każdym razem wszystkich serwerów:
- lista jest ważna przez 30 s (zmienna `GATEWAY_TOOLS_CACHE_TTL`, `0` wyłącza pamięć podręczną), potem jest pobierana ponownie przy najbliższym listowaniu. Nowe narzędzie serwera klienci zobaczą więc najpóźniej po tym czasie,
- nieudane pobranie (serwer niedostępny) jest zapamiętywane na 10 s. Przez ten czas niedostępny serwer jest pomijany od razu, zamiast przy każdym listowaniu czekać na limit czasu połączenia,
- zmiana konfiguracji serwera albo jego usunięcie przez API unieważnia jego listę,
- równoczesne listowania czekają na jedno wspólne pobranie, więc serwer nie jest odpytywany wielokrotnie naraz.

Uprawnienia klienta są nakładane na listę przy każdym żądaniu, więc pamięć podręczna jest wspólna dla wszystkich klientów.

### Połączenia z serwerami (pula sesji)

Brama utrzymuje jedną trwałą sesję MCP z każdym serwerem i współdzieli ją między wszystkimi wywołaniami i klientami (`gateway/session_pool.py`). Połączenie i inicjalizacja sesji odbywają się raz, przy pierwszym użyciu serwera, a serwer stdio działa jako jeden stały proces potomny bramy. Współdzielenie jest bezpieczne, bo MCP dopasowuje odpowiedzi do żądań po identyfikatorze, a uprawnienia i limity sprawdza brama, zanim wywołanie trafi do sesji.

Obsługa awarii:
- zerwana sesja (koniec procesu stdio, restart serwera, sesja nieznana serwerowi Streamable HTTP) jest odrzucana, a następne wywołanie otwiera nową,
- sesja nieużywana dłużej niż 30 s jest przed użyciem sprawdzana pingiem MCP, więc restart serwera w czasie bezczynności nie powoduje błędu,
- wywołanie przerwane awarią połączenia nie jest ponawiane automatycznie, bo nie wiadomo, czy narzędzie zdążyło się wykonać (semantyka „co najwyżej raz”),
- zmiana konfiguracji serwera przez `POST /api/servers` zamyka starą sesję, a następne wywołanie otwiera sesję według nowej konfiguracji; `DELETE /api/servers/{nazwa}` zamyka sesję (dla stdio kończy proces serwera), a wywołania w toku do tego serwera kończą się błędem,
- przy zatrzymaniu bramy wszystkie sesje są zamykane, a procesy serwerów stdio kończone.

Nawiązanie i zerwanie sesji widać w logu jako zdarzenia `backend_connected` i `backend_disconnected`.

## Logi i obserwowalność

Brama zapisuje zdarzenia na standardowe wyjście w formacie JSON (jedna linia = jedno zdarzenie), dzięki czemu logi można bezpośrednio wczytać do narzędzi analizy logów i filtrować po polach. W Dockerze podgląd daje `docker compose logs gateway`. Przykład:

```json
{"ts": "2026-12-10T16:26:18.328+00:00", "level": "INFO", "event": "tool_call", "request_id": "e2a3129d8617", "client": "assistant", "tool": "weather__get_weather", "server": "weather", "status": "ok", "latency_ms": 10.24, "arguments": {"city": "Kraków", "api_key": "***", "note": "kontakt: <email>"}, "error": null}
```

Rejestrowane zdarzenia:
- `tool_call` – każde wywołanie narzędzia: klient, narzędzie, serwer, wynik (`status`), czas i zamaskowane argumenty. Możliwe statusy to `ok`, `tool_error` (narzędzie zgłosiło błąd), `unauthorized`, `rate_limited`, `denied`, `invalid_name`, `unknown_server`, `timeout` i `error`,
- `tools_list` – listowanie narzędzi: klient, liczba zwróconych narzędzi, czas (listowanie wykonywane przez SDK przy `tools/call` w wersji 2026-07-28 ma poziom `DEBUG` i `purpose: "schema_lookup"`),
- `backend_unavailable` – serwer MCP nie odpowiedział przy listowaniu narzędzi,
- `backend_connected` / `backend_disconnected` – nawiązanie sesji z serwerem (z czasem połączenia) i jej zerwanie (z przyczyną),
- `auth_failed` – nieudane uwierzytelnienie (`area`: `mcp` lub `admin`), z adresem IP, ale bez podanego klucza,
- `server_added` / `server_removed` – dodanie lub usunięcie serwera przez API administracyjne,
- `gateway_started` – start bramy z listą serwerów i klientów.

Ochrona prywatności w logach:
- wartości pól o wrażliwych nazwach (np. `password`, `api_key`, `token`, `authorization`, `session_id`) są zastępowane przez `***`,
- tokeny (`Bearer ...`, JWT) i adresy e-mail są wycinane także z innych pól,
- teksty dłuższe niż 200 znaków są obcinane,
- treść wyników narzędzi i klucze dostępowe nie są zapisywane w ogóle.

Przy nieoczekiwanym błędzie klient dostaje ogólny komunikat z identyfikatorem żądania, np. `Gateway Error: tool call failed (request_id=9ea68fca0ff0)`, a pełne szczegóły ze śladem stosu są w logu pod tym samym `request_id`.

Poziom szczegółowości logów ustawia zmienna `GATEWAY_LOG_LEVEL` (domyślnie `INFO`; `WARNING` zostawia tylko odmowy i błędy).

### Metryki (`/api/metrics`)

Endpoint (klucz administratora) zwraca metryki wywołań narzędzi w czterech przekrojach: łącznie (`total`), per klient (`clients`), per serwer (`servers`) i per narzędzie (`tools`). Dla każdego jest liczba wywołań, liczba błędów bramy i ich odsetek, podział na statusy (te same co w logu `tool_call`) oraz opóźnienia. Skrócony przykład:

```json
{
  "latency_window": 1000,
  "total": {"calls": 6, "errors": 1, "error_rate": 0.1667,
            "statuses": {"ok": 4, "tool_error": 1, "unknown_server": 1},
            "latency_ms": {"samples": 5, "avg": 262.334, "p50": 1.85, "p95": 1304.79, "p99": 1304.79, "max": 1304.79}},
  "clients": {"benchmark": {"calls": 6, "...": "..."}},
  "servers": {"math": {"calls": 5, "errors": 0, "statuses": {"ok": 4, "tool_error": 1}, "...": "..."}},
  "tools": {"math__calculate": {"calls": 4, "...": "..."}, "math__nope": {"calls": 1, "...": "..."}}
}
```

(`max` 1305 ms to pierwsze wywołanie, przy którym brama uruchamiała proces serwera stdio.)

Zasady liczenia:
- `errors` to błędy po stronie bramy lub połączenia (odmowy, limit, przekroczony czas, niedostępny serwer). `tool_error`, czyli błąd zgłoszony przez samo narzędzie, nie jest błędem bramy, ale widać go w `statuses`,
- wywołania odrzucone przed skierowaniem do serwera (brak uprawnień, limit, nieznany serwer, błędna nazwa) liczą się w `total` i `clients`, ale nie tworzą wpisów w `servers` i `tools`, bo ich nazwy pochodzą od klienta. Ich czas nie trafia do rozkładu opóźnień, żeby nie zaniżać percentyli,
- percentyle liczone są z ostatnich 1000 wywołań danego przekroju, a liczniki od startu bramy, więc pamięć zajmowana przez metryki nie rośnie z czasem działania,
- jeden przekrój może mieć najwyżej 200 kluczy; wywołania kolejnych nazw narzędzi są sumowane pod kluczem `_other`, co chroni przed zapełnieniem pamięci wymyślonymi nazwami.

## Testy Jednostkowe (Pytest)

Aby uruchomić testy integracyjne i routingu z użyciem asynchronicznego klienta TestClient:
1. Zainstaluj środowisko `pip install -r requirements.txt`
2. Wywołaj komendę:
```bash
pytest -v
```
Testy same ustawiają testowe klucze (`tests/conftest.py`), więc nie potrzebują pliku `.env`.

## Pomiar narzutu bramy

Skrypt `benchmarks/overhead.py` mierzy, ile czasu dokłada brama do wywołania narzędzia. Sam uruchamia serwer matematyczny (w trybach SSE i Streamable HTTP) oraz bramę na wolnych portach, więc nie wymaga Dockera ani pliku `.env`. Dla każdego transportu mierzy to samo wywołanie `calculate("2 + 2")` dwiema ścieżkami:
- **bezpośrednio:** klient → serwer,
- **przez bramę:** klient → (SSE albo Streamable HTTP) → brama → (transport) → serwer.

Narzut bramy to różnica opóźnień obu ścieżek. Każda ścieżka jest mierzona w dwóch scenariuszach: jeden klient wywołujący narzędzie kolejno (czyste opóźnienie) oraz kilku klientów jednocześnie (opóźnienie i przepustowość pod obciążeniem). Wywołania zakończone błędem nie są wliczane do opóźnień i są raportowane osobno.

```bash
python benchmarks/overhead.py --label po_puli      # pomiar, wynik w benchmarks/results/overhead_po_puli.json
python benchmarks/plot_overhead.py                 # wykresy PNG (300 DPI) dla wszystkich wyników
python benchmarks/plot_overhead.py --compare przed_pula po_puli --names "bez puli sesji" "z pulą sesji" \
    --title "Narzut bramy MCP przed i po wprowadzeniu puli sesji"
```

Tryb `--compare` rysuje narzut bramy z dwóch pomiarów i wypisuje tabelę z wynikami (Markdown).

### Wyniki: pula sesji

Pomiary bez puli sesji (każde wywołanie otwierało nowe połączenie z serwerem) i z pulą, wykonane bezpośrednio po sobie na tym samym komputerze (200 wywołań na scenariusz, mediana):

| Transport | Scenariusz | Narzut bez puli | Narzut z pulą | Przepustowość bramy bez puli | Przepustowość bramy z pulą |
|---|---|---|---|---|---|
| Streamable HTTP | jeden klient | +23 ms | +3,6 ms | – | – |
| Streamable HTTP | 10 klientów jednocześnie | +192 ms | +17 ms | 45 wywołań/s | 204 wywołań/s |
| SSE | jeden klient | +19 ms | +3,8 ms | – | – |
| SSE | 10 klientów jednocześnie | +138 ms | +15 ms | 63 wywołań/s | 276 wywołań/s |
| stdio | jeden klient | +1702 ms | +3,8 ms | – | – |
| stdio | 10 klientów jednocześnie | +2375 ms | +22 ms | 4,2 wywołań/s | 382 wywołań/s |

Wykres: `benchmarks/results/porownanie_przed_pula_vs_po_puli.png`, surowe dane: `benchmarks/results/overhead_*.json`. Wartości bezwzględne zależą od obciążenia komputera, dlatego porównywane pomiary należy wykonywać bezpośrednio po sobie.

Parametry: `--calls` (liczba mierzonych wywołań, domyślnie 200), `--warmup` (wywołania rozgrzewające, domyślnie 10), `--concurrency` (liczba klientów w scenariuszu współbieżnym, domyślnie 10), `--transports` (podzbiór transportów brama → serwer), `--gateway-transport` (transport klient → brama: `sse` albo `streamable_http`, domyślnie `sse`), `--protocol` (wersja protokołu we wszystkich połączeniach: `auto`, czyli 2026-07-28, albo `legacy`, czyli 2025-11-25; domyślnie `auto`).

### Wyniki: transport klient → brama

Te same pomiary (z pulą sesji), gdy klient łączy się z bramą przez SSE (`/sse`) albo przez bezstanowy Streamable HTTP (`/mcp`), wykonane bezpośrednio po sobie:

| Transport brama → serwer | Scenariusz | Narzut: klient przez SSE | Narzut: klient przez Streamable HTTP | Przepustowość: SSE | Przepustowość: Streamable HTTP |
|---|---|---|---|---|---|
| Streamable HTTP | jeden klient | +4,5 ms | +2,8 ms | – | – |
| Streamable HTTP | 10 klientów jednocześnie | +24 ms | +20 ms | 177 wywołań/s | 195 wywołań/s |
| SSE | jeden klient | +3,7 ms | +3,0 ms | – | – |
| SSE | 10 klientów jednocześnie | +20 ms | +22 ms | 262 wywołań/s | 266 wywołań/s |
| stdio | jeden klient | +3,9 ms | +3,1 ms | – | – |
| stdio | 10 klientów jednocześnie | +22 ms | +15 ms | 379 wywołań/s | 487 wywołań/s |

Tryb bezstanowy nie zwiększa narzutu: różnice między transportami są rzędu 1 ms, czyli na poziomie rozrzutu między powtórzeniami pomiaru. Wykres: `benchmarks/results/porownanie_klient_sse_vs_klient_http.png`.

### Wyniki: wersja protokołu 2025-11-25 a 2026-07-28

Powyższe pomiary powstały w wersji 2025-11-25. Opcja `--protocol` (`legacy` albo `auto`) wybiera wersję dla wszystkich połączeń: klienta z serwerem, klienta z bramą (`/mcp`) i bramy z serwerami. Pierwszy pomiar w wersji 2026-07-28 wykazał narzut ok. 2,5–3 razy większy niż w 2025-11-25. Przyczyną było to, że SDK przy każdym `tools/call` wywołuje handler `tools/list` bramy, a ten odpytywał wszystkie serwery (zob. „Wersje protokołu MCP”). Po dodaniu pamięci podręcznej list narzędzi wszystkie warianty zmierzono ponownie, bezpośrednio po sobie. Wariant bez pamięci podręcznej to obecna brama z `GATEWAY_TOOLS_CACHE_TTL=0`:

| Transport brama → serwer | Scenariusz | 2026-07-28 bez pamięci podręcznej | 2025-11-25 | 2026-07-28 |
|---|---|---|---|---|
| Streamable HTTP | jeden klient | +4,7 ms | +2,0 ms | +1,9 ms |
| Streamable HTTP | 10 klientów jednocześnie | 378 wywołań/s | 329 wywołań/s | 485 wywołań/s |
| SSE | jeden klient | +4,6 ms | +1,9 ms | +2,0 ms |
| SSE | 10 klientów jednocześnie | 337 wywołań/s | 498 wywołań/s | 473 wywołań/s |
| stdio | jeden klient | +4,8 ms | +1,8 ms | +2,1 ms |
| stdio | 10 klientów jednocześnie | 489 wywołań/s | 827 wywołań/s | 892 wywołań/s |

Z pamięcią podręczną narzut bramy jest w obu wersjach taki sam: ok. 2 ms, różnice do 0,3 ms. Bez niej klient w wersji 2026-07-28 płaci przy trzech serwerach ok. 2,7 ms więcej za każde wywołanie, a koszt rośnie z liczbą serwerów (zob. „Pomiary skalowalności”). Bezstanowa wersja 2026-07-28 daje wyższą przepustowość przy Streamable HTTP (485 wobec 329 wywołań/s). Przy pozostałych transportach różnica mieści się w rozrzucie pomiaru.

Pierwsze pomiary wykonano, gdy komputer był obciążony innymi programami. Dały wyższe wartości (ok. +4 ms z pamięcią podręczną i +11–13 ms bez niej), ale te same wnioski. Wykresy: `benchmarks/results/porownanie_protokol_2025_vs_protokol_2026.png` i `benchmarks/results/porownanie_bez_pamieci_2026_vs_protokol_2026.png`.

## Pomiary skalowalności

Skrypt `benchmarks/scalability.py` sam uruchamia środowisko i wykonuje dwa eksperymenty:

```bash
python benchmarks/scalability.py --label wynik    # wynik w benchmarks/results/scalability_wynik.json
python benchmarks/plot_scalability.py             # wykresy PNG (300 DPI) i tabele Markdown
```

Opcja `--protocol` wybiera wersję protokołu we wszystkich połączeniach (domyślnie `auto`, czyli 2026-07-28).

**Eksperyment 1: liczba serwerów MCP.** Brama startuje z jednym serwerem, a kolejne (do 50, Streamable HTTP) są dodawane w trakcie działania przez API administracyjne. Pomiar wykonano dwa razy, za każdym razem na nowej instancji bramy: z pamięcią podręczną list narzędzi i bez niej (`GATEWAY_TOOLS_CACHE_TTL=0`). Protokół 2026-07-28, mediana ze 100 żądań:

| Serwery MCP | tools/list z pamięcią podręczną | tools/list bez pamięci podręcznej | tools/call z pamięcią podręczną | tools/call bez pamięci podręcznej |
|---|---|---|---|---|
| 1 | 1,5 ms | 3,1 ms | 4,0 ms | 5,6 ms |
| 5 | 1,5 ms | 6,4 ms | 3,5 ms | 8,9 ms |
| 10 | 1,7 ms | 11 ms | 4,5 ms | 13 ms |
| 20 | 2,2 ms | 19 ms | 4,1 ms | 21 ms |
| 30 | 2,6 ms | 26 ms | 4,4 ms | 31 ms |
| 50 | 3,1 ms | 48 ms | 4,7 ms | 47 ms |

tools/list bezpośrednio do jednego serwera, bez bramy: 1,5 ms (mediana).

Bez pamięci podręcznej czas listowania rośnie liniowo, o ok. 0,9 ms na serwer. Serwery są odpytywane równolegle, więc nie wynika to z czekania na nie po kolei, lecz z pracy procesora bramy: odpowiedź każdego serwera jest przetwarzana (parsowanie, walidacja, zmiana nazw narzędzi) w jednej pętli zdarzeń. W wersji 2026-07-28 ten sam koszt obciąża każde wywołanie narzędzia, bo SDK przed wywołaniem pobiera listę narzędzi bramy (zob. „Wersje protokołu MCP”). Dlatego bez pamięci podręcznej tools/call przy 50 serwerach trwa 47 ms.

Z pamięcią podręczną brama nie odpytuje serwerów, tylko scala zapamiętane listy. Przy 50 serwerach tools/list trwa 3,1 ms, a tools/call 4,7 ms, wobec 1,5 i 4,0 ms przy jednym serwerze. Niewielki wzrost wynika ze składania listy 50 narzędzi przy każdym żądaniu. Samo przekazanie wywołania nie zależy od liczby serwerów, bo routing to wyszukanie serwera po prefiksie nazwy. Założenie projektowe 10–50 serwerów jest więc spełnione z zapasem.

**Eksperyment 2: liczba klientów i instancji bramy.** Klienci łączą się przez bezstanowy endpoint `/mcp` i są przydzielani do instancji bramy po kolei, jak przez load balancer. Każda instancja ma własny serwer stdio. Obciążenie generuje 8 procesów naraz, bo pojedynczy proces Pythona nie wysyła więcej niż ok. 600 wywołań/s i sam ograniczałby wynik. Pomiary w obu wersjach protokołu wykonano bezpośrednio po sobie:

| Instancje bramy | Maks. przepustowość: 2026-07-28 | Maks. przepustowość: 2025-11-25 | Opóźnienie p50 przy 50 klientach: 2026-07-28 | Opóźnienie p50 przy 50 klientach: 2025-11-25 |
|---|---|---|---|---|
| 1 | 916 wywołań/s | 954 wywołań/s | 57 ms | 70 ms |
| 2 | 1642 wywołań/s (1,8×) | 1566 wywołań/s (1,6×) | 28 ms | 30 ms |
| 4 | 2548 wywołań/s (2,8×) | 2462 wywołań/s (2,6×) | 18 ms | 16 ms |

Jedna instancja osiąga maksymalną przepustowość (ok. 900–950 wywołań/s) już przy 5–10 klientach. Dalszy wzrost liczby klientów wydłuża tylko kolejkę, więc opóźnienie rośnie liniowo. Dwie instancje dają 1,6–1,8× więcej, a cztery 2,6–2,8×. Wzrost jest mniejszy niż proporcjonalny, bo wszystkie procesy współdzielą procesor jednego komputera: instancje bramy, serwery stdio i 8 procesów generujących obciążenie. Wersja protokołu nie wpływa na skalowanie: różnice między wersjami mieszczą się w rozrzucie pomiaru. Wyjątkiem jest pojedynczy punkt (jedna instancja, 50 klientów, wersja 2025-11-25: 666 wywołań/s wobec 914 przy 25 klientach).

Wartości bezwzględne silnie zależą od obciążenia komputera innymi programami. Ten sam eksperyment przy otwartej przeglądarce dał dla jednej instancji ok. 290 wywołań/s, a pomiar z 10 grudnia 2026 (`benchmarks/results/scalability_bez_pamieci_2025.json`) ok. 510. Kod z 10 grudnia, zmierzony przy otwartej przeglądarce na przemian z obecnym, dał przy 50 klientach i jednej instancji te same ok. 270 wywołań/s co kod obecny. Różnice wynikają więc z obciążenia maszyny, nie ze zmian w bramie. Tabele powyżej pochodzą z pomiaru po zamknięciu zbędnych programów. Porównywać należy wyniki w obrębie jednego pomiaru.

Wykresy: `benchmarks/results/scalability_wynik_servers.png`, `benchmarks/results/scalability_wynik_clients.png` (wersja 2026-07-28) i `benchmarks/results/scalability_wynik_2025_clients.png` (wersja 2025-11-25).

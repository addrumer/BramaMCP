# Podsumowanie architektury (Brama MCP)

Dokument opisuje decyzje projektowe bramy i ich uzasadnienie. Instrukcja uruchomienia, konfiguracja i pełne wyniki pomiarów znajdują się w [README.md](../README.md).

## 1. Ogólny przepływ żądania

```
asystent AI ──(/mcp lub /sse)──> uwierzytelnienie ──> limit żądań ──> uprawnienia ──> routing ──> pula sesji ──(SSE / Streamable HTTP / stdio)──> serwer MCP
```

| Moduł | Odpowiedzialność |
|---|---|
| `gateway/main.py` | aplikacja FastAPI: endpointy dla klientów (`/mcp`, `/sse`), API administracyjne, uwierzytelnienie, cykl życia |
| `gateway/router.py` | obsługa `tools/list` (agregacja) i `tools/call` (routing) |
| `gateway/registry.py` | rejestr serwerów MCP (z pliku konfiguracyjnego i z API) |
| `gateway/session_pool.py` | trwałe sesje MCP z serwerami podrzędnymi |
| `gateway/transports.py` | jedyne miejsce, które wie, jak połączyć się z serwerem danego typu |
| `gateway/security.py` | klienci, klucze i uprawnienia do narzędzi |
| `gateway/rate_limit.py` | limity żądań klientów (token bucket) |
| `gateway/observability.py` | logi strukturalne JSON z maskowaniem danych |
| `gateway/metrics.py` | metryki opóźnień i błędów (`/api/metrics`) |

## 2. Agregacja i routing z prefiksem nazwy

Brama łączy narzędzia wielu serwerów w jedną listę. Aby uniknąć konfliktów nazw (dwa serwery z narzędziem `get_data`), każde narzędzie dostaje prefiks serwera: `{serwer}__{narzędzie}`.

- `tools/list` odpytuje wszystkie serwery równolegle (`asyncio.gather`) i kopiuje opisy narzędzi, zmieniając wyłącznie nazwę. Schematy wejścia i wyjścia oraz adnotacje są przekazywane bez zmian.
- `tools/call` dzieli nazwę na pierwszym `__`, wybiera serwer z rejestru i przekazuje wywołanie z oryginalną nazwą narzędzia. Routing to wyszukanie w słowniku, więc jego koszt nie zależy od liczby serwerów (potwierdzone pomiarem).
- Nazwy serwerów nie mogą zawierać `__`, co gwarantuje jednoznaczny podział nazwy.

## 3. Transporty i niezależność od implementacji serwerów

**Brama → serwery.** Obsługiwane są trzy transporty MCP: SSE (wprowadzony w wersji protokołu 2024-11-05), Streamable HTTP (od 2025-03-26) i stdio (serwer jako proces potomny). Każdy transport to jedna funkcja w `gateway/transports.py` zarejestrowana w słowniku `TRANSPORTS`; reszta bramy dostaje gotową sesję MCP z uzgodnioną wersją protokołu i nie zależy od transportu.

**Wersje protokołu.** MCP ma dwie generacje wersji: 2024-11-05…2025-11-25 uzgadniane żądaniem `initialize` oraz bezstanową 2026-07-28 z `server/discover` i wersją w kopercie każdego żądania (bez `initialize` i `ping`). Brama uzgadnia wersję osobno z każdym serwerem: najpierw proponuje najnowszą przez `server/discover`, a gdy serwer jej nie zna, wraca do `initialize` (opcja `protocol: legacy` pomija tę próbę). Wersja klienta i wersja serwera są od siebie niezależne: brama przekłada komunikaty, więc klient w wersji 2026-07-28 korzysta z serwera znającego tylko 2024-11-05. Współpracę z inną implementacją sprawdza test z serwerem napisanym ręcznie bez SDK (`mock_servers/legacy_server`), a serwer zgłaszający nieznaną wersję jest odrzucany z czytelną przyczyną. Uzgodniona wersja i implementacja serwera są widoczne w `GET /api/servers` i w logu.

**Nowy serwer bez zmian w kodzie.** Serwer dodaje się wpisem w pliku konfiguracyjnym albo przez `POST /api/servers` w trakcie działania bramy, a usuwa przez `DELETE /api/servers/{nazwa}` (zamyka to też sesję z serwerem). `GET /api/servers` pokazuje stan połączenia z każdym serwerem, a z `?check=true` sprawdza wszystkie serwery aktywnie (połączenie i ping MCP). Serwery stdio można dodać wyłącznie w pliku konfiguracyjnym, bo przez API oznaczałoby to uruchamianie dowolnych komend na maszynie bramy.

**Klienci → brama.** Domyślnym endpointem jest `/mcp` (Streamable HTTP) w trybie bezstanowym z odpowiedziami JSON. Brama nie przechowuje sesji klientów, a każde żądanie jest samodzielnie uwierzytelniane, więc dowolna instancja bramy może obsłużyć dowolne żądanie. Pozwala to skalować bramę poziomo za zwykłym load balancerem, bez przyklejania klienta do instancji. Endpoint `/sse` pozostaje dla klientów obsługujących tylko starszy transport.

Szczegóły techniczne integracji z FastAPI:
- endpointy MCP są surowymi aplikacjami ASGI, bo transporty SDK same zarządzają strumieniem odpowiedzi; dlatego uwierzytelnienie odbywa się we własnym middleware na poziomie nagłówków ASGI, a nie przez `Depends`,
- `/mcp` jest zarejestrowany jako trasa, a nie `app.mount`, bo mount przekierowuje `/mcp` na `/mcp/`, a klienci Streamable HTTP nie podążają za przekierowaniem żądania POST,
- przy `/sse` czyszczone jest `scope["root_path"]`, aby klient dostał poprawny adres `/messages`.

## 4. Pula sesji z serwerami

Pierwsza wersja bramy otwierała nowe połączenie przy każdym wywołaniu (połączenie, inicjalizacja sesji MCP, wywołanie), a dla serwera stdio uruchamiała nowy proces. Pomiar wykazał narzut ok. 20 ms (SSE, Streamable HTTP) i ok. 1,7 s (stdio) na wywołanie.

Pula utrzymuje jedną trwałą sesję na serwer, współdzieloną przez wszystkie wywołania i wszystkich klientów:
- współdzielenie jest bezpieczne, bo JSON-RPC dopasowuje odpowiedzi do żądań po identyfikatorze, a sesja z serwerem nie niesie tożsamości klienta (uprawnienia sprawdza brama wcześniej),
- każda sesja żyje we własnym zadaniu asyncio, bo transporty SDK używają grup zadań anyio, które muszą być otwierane i zamykane w tym samym zadaniu,
- sesja zerwana (koniec procesu, restart serwera, wygaszona sesja Streamable HTTP) jest odrzucana, a sesja nieużywana ponad 30 s jest przed użyciem sprawdzana pingiem,
- błędy pojedynczego żądania i przekroczenia czasu nie zamykają sesji, bo przerwałoby to wywołania innych klientów,
- wywołania narzędzi nie są ponawiane automatycznie: po zerwaniu połączenia w trakcie wywołania nie wiadomo, czy narzędzie zostało wykonane (semantyka „co najwyżej raz”).

Po wprowadzeniu puli narzut spadł do ok. 3,7 ms dla wszystkich transportów.

**Pamięć podręczna list narzędzi.** Brama zapamiętuje listę narzędzi każdego serwera na 30 s, a nieudane pobranie na 10 s. Powody są dwa. Bez niej czas `tools/list` rośnie liniowo z liczbą serwerów (ok. 0,9 ms na serwer; przy 50 serwerach 48 ms zamiast 3,1 ms). Do tego w wersji 2026-07-28 SDK przy każdym `tools/call` przez Streamable HTTP wywołuje handler `tools/list` bramy, żeby sprawdzić nagłówki `Mcp-Param-*` względem schematu narzędzia. Bez pamięci podręcznej każde wywołanie narzędzia odpytywałoby wszystkie serwery. Pomiar przy trzech serwerach wykazał wtedy narzut ok. 2,5 razy większy (4,7 ms zamiast 1,9 ms). To wewnętrzne listowanie nie zużywa też limitu żądań klienta. Brama rozpoznaje je po nagłówku `Mcp-Method`, któremu ufa tylko tam, gdzie SDK sprawdza jego zgodność z treścią żądania (`/mcp`, wersja 2026-07-28). Wpis dotyczy konkretnej konfiguracji serwera, a równoczesne listowania czekają na jedno pobranie.

## 5. Odporność na awarie serwerów

- **Izolacja awarii:** niedostępny serwer jest pomijany w `tools/list` (lista pozostałych narzędzi jest zwracana normalnie), a jego awaria nie wpływa na wywołania innych serwerów.
- **Limity czasu:** 5 s na pobranie listy narzędzi z serwera, 10 s na wywołanie narzędzia i 10 s na nawiązanie sesji.
- **Błędy jako wynik, nie wyjątek:** błędy wywołania wracają do klienta jako `CallToolResult` z `isError=True`, zgodnie ze specyfikacją MCP.
- **Brak wycieku szczegółów:** klient dostaje tylko informacje, które sam podał (np. nazwę narzędzia) albo ogólny komunikat z identyfikatorem żądania; adresy serwerów i treści wyjątków trafiają wyłącznie do logu.

## 6. Bezpieczeństwo

- **Uwierzytelnienie:** każdy klient (asystent AI) ma własny klucz, a API administracyjne osobny klucz administratora. Klucze są wymagane do startu bramy, muszą być różne i są porównywane w stałym czasie (`hmac.compare_digest`).
- **Zasada najmniejszych uprawnień:** każdy klient ma listę dozwolonych narzędzi (wzorce, np. `weather__*`). Uprawnienia są sprawdzane w dwóch miejscach: `tools/list` zwraca tylko dozwolone narzędzia, a `tools/call` sprawdza uprawnienie ponownie przed jakimkolwiek routingiem, bo klient może wywołać narzędzie po nazwie bez listowania. Odmowa nie zdradza, czy dany serwer istnieje.
- **Izolacja sesji:** sesja SSE jest powiązana z klientem, który ją otworzył; inny klient nie może do niej pisać nawet ze znanym identyfikatorem.
- **Izolacja serwerów:** serwery nie są dostępne dla klientów bezpośrednio, każdy ma osobną sesję, a dane uwierzytelniające do serwerów (nagłówki, zmienne środowiskowe) są ukrywane w `GET /api/servers`. Serwer stdio nie dziedziczy środowiska bramy: dostaje tylko bezpieczne zmienne systemowe (np. `PATH`) i zmienne ze swojej konfiguracji, więc nie widzi kluczy API bramy (test `test_stdio_server_does_not_see_gateway_secrets`).
- **Limity żądań:** token bucket na klienta; odrzucone z braku uprawnień wywołania też zużywają limit, co utrudnia masowe sondowanie nazw narzędzi.

## 7. Obserwowalność

- Każde wywołanie narzędzia daje dokładnie jeden wpis `tool_call` w logu JSON: identyfikator żądania, klient, narzędzie, serwer, wynik (`status`), czas i argumenty.
- Argumenty są maskowane (wartości pól o wrażliwych nazwach, tokeny Bearer/JWT, adresy e-mail, obcinanie długich tekstów); treść wyników narzędzi i klucze nie są logowane.
- Logowane są też: listowanie narzędzi, nieudane uwierzytelnienia, zmiany konfiguracji przez API oraz nawiązanie i zerwanie sesji z serwerami.
- `/api/metrics` udostępnia metryki łącznie oraz per klient, serwer i narzędzie: liczbę wywołań, błędy według przyczyny i percentyle opóźnień (p50, p95, p99). Percentyle liczone są z okna ostatnich 1000 wywołań, a liczba kluczy jest ograniczona, więc pamięć metryk nie rośnie z czasem działania ani z liczbą nazw narzędzi wymyślonych przez klientów.

## 8. Wydajność i skalowalność (wyniki pomiarów)

Skrypty w `benchmarks/` same uruchamiają środowisko i zapisują wyniki w JSON oraz wykresy PNG.

- **Narzut bramy** (`overhead.py`): ok. 2 ms na wywołanie przy jednym kliencie, niezależnie od transportu (ok. 3–4 ms, gdy komputer był obciążony innymi programami); tryb bezstanowy `/mcp` nie zwiększa narzutu względem SSE.
- **Wersja protokołu** (`overhead.py --protocol`): z pamięcią podręczną list narzędzi narzut w wersjach 2025-11-25 i 2026-07-28 jest taki sam (ok. 2 ms). Bez niej klienci 2026-07-28 płacą przy trzech serwerach ok. 4,7 ms, a koszt rośnie z liczbą serwerów.
- **Liczba serwerów** (`scalability.py`, 1–50 serwerów): z pamięcią podręczną przy 50 serwerach `tools/list` trwa 3,1 ms, a `tools/call` 4,7 ms (1,5 i 4,0 ms przy jednym serwerze). Bez niej oba rosną liniowo o ok. 0,9 ms na serwer (48 i 47 ms przy 50), bo odpowiedzi wszystkich serwerów są przetwarzane w jednej pętli zdarzeń bramy, a w wersji 2026-07-28 SDK pobiera listę przed każdym wywołaniem.
- **Skalowanie poziome:** maksymalna przepustowość 1, 2 i 4 instancji bramy to 916, 1642 i 2548 wywołań/s (1,8× i 2,8×; w wersji 2025-11-25 1,6× i 2,6×). Wszystkie procesy działały na jednym komputerze. Wartości bezwzględne silnie zależą od obciążenia maszyny innymi programami: przy otwartej przeglądarce jedna instancja dawała ok. 290 wywołań/s, a ponowny pomiar starszego kodu potwierdził, że różnice nie wynikają ze zmian w bramie.

## 9. Ograniczenia i możliwy rozwój

- Stan lokalny dla instancji: limity żądań, metryki i serwery dodane przez API dotyczą jednej instancji. Przy wielu instancjach wspólny limit wymagałby zewnętrznego magazynu (np. Redis), a źródłem prawdy o serwerach powinien być plik konfiguracyjny.
- Rejestr serwerów i metryki są przechowywane w pamięci i nie przetrwają restartu.
- Brama nie szyfruje połączeń (zwykłe HTTP). Poza komputerem lokalnym wymaga terminacji TLS przed sobą, np. w reverse proxy lub load balancerze, który i tak jest potrzebny przy wielu instancjach.
- Uwierzytelnienie opiera się na stałych kluczach API przypisanych klientom, zgodnie z przyjętymi założeniami. Zmiana lub odwołanie klucza wymaga restartu bramy. Specyfikacja MCP przewiduje dla transportów HTTP autoryzację OAuth 2.1: tokeny o ograniczonym czasie ważności i zakresie, wydawane przez zewnętrzny serwer autoryzacji. Brama mogłaby weryfikować takie tokeny w miejscu kluczy, bez zmian w routingu i kontroli dostępu.
- Serwery stdio działają jako procesy potomne bramy, z jej uprawnieniami systemowymi (użytkownik, pliki, sieć). Oddzielenie środowiska chroni klucze bramy, ale nie ogranicza dostępu procesu do plików. Pełną izolację daje uruchomienie serwera w osobnym kontenerze i połączenie przez HTTP, jak w przypadku serwerów `weather` i `math` w `docker-compose.yml`.
- Brama przekazuje narzędzia (`tools/*`); zasoby (`resources/*`) i prompty (`prompts/*`) MCP nie są agregowane.
- Lista narzędzi serwera odświeża się po upływie czasu ważności. Odświeżanie na powiadomienie `notifications/tools/list_changed` pokazywałoby nowe narzędzia od razu, a odświeżanie w tle (zwracanie poprzedniej listy w trakcie pobierania nowej) usunęłoby sporadyczne dłuższe listowania po wygaśnięciu wpisu.
- Metryki są udostępniane w formacie JSON; eksport w formacie Prometheus/OpenTelemetry pozwoliłby podłączyć gotowe narzędzia do wykresów i alertów.

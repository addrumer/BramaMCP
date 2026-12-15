# Stan projektu

Część praktyczna pracy inżynierskiej „Projekt i implementacja bramy agregującej dostęp do wielu serwerów narzędzi dla asystentów AI”. Implementacja ukończona (grudzień 2026), sprawdzona testami automatycznymi oraz w Dockerze (Python 3.11).

## Zakres

- Agregacja wielu serwerów MCP pod jednym endpointem, z prefiksami nazw narzędzi (`serwer__narzędzie`).
- Transporty do serwerów: SSE, Streamable HTTP i stdio; transporty dla klientów: bezstanowy Streamable HTTP (`/mcp`) i SSE (`/sse`).
- Wersje protokołu MCP od 2024-11-05 do 2026-07-28: brama uzgadnia wersję osobno z każdym serwerem i obsługuje klientów obu generacji protokołu.
- Osobny klucz i lista dozwolonych narzędzi dla każdego klienta, limity żądań (token bucket).
- Pula trwałych sesji MCP z serwerami podrzędnymi i pamięć podręczna list narzędzi.
- Rejestr serwerów zmieniany bez restartu (`/api/servers`): dodawanie, usuwanie, stan połączenia i uzgodniona wersja protokołu.
- Logi strukturalne z maskowaniem danych wrażliwych, metryki per klient, serwer i narzędzie (`/api/metrics`).
- Testy (pytest) oraz pomiary narzutu i skalowalności (`benchmarks/`).

## Najważniejsze wyniki pomiarów

- Narzut bramy: ok. 2 ms na wywołanie przy jednym kliencie, w obu wersjach protokołu i dla każdego transportu.
- 50 serwerów za bramą: wywołanie narzędzia 4,7 ms, lista narzędzi 3,1 ms.
- Skalowanie poziome: 1, 2 i 4 instancje bramy obsługują do 916, 1642 i 2548 wywołań/s.

Szczegóły, instrukcja uruchomienia i wyniki pomiarów: [README.md](README.md).

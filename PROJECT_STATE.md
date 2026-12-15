# Stan projektu

Część praktyczna pracy inżynierskiej „Projekt i implementacja bramy agregującej dostęp do wielu serwerów narzędzi dla asystentów AI”. Implementacja ukończona (grudzień 2026).

## Zakres

- Agregacja wielu serwerów MCP pod jednym endpointem, z prefiksami nazw narzędzi (`serwer__narzędzie`).
- Transporty do serwerów: SSE, Streamable HTTP i stdio; transporty dla klientów: bezstanowy Streamable HTTP (`/mcp`) i SSE (`/sse`).
- Osobny klucz i lista dozwolonych narzędzi dla każdego klienta, limity żądań (token bucket).
- Pula trwałych sesji MCP z serwerami podrzędnymi.
- Logi strukturalne z maskowaniem danych wrażliwych, metryki (`/api/metrics`), dodawanie serwerów bez restartu (`/api/servers`).
- Testy (pytest) oraz pomiary narzutu i skalowalności (`benchmarks/`).

Szczegóły, instrukcja uruchomienia i wyniki pomiarów: [README.md](README.md).

"""Wykresy narzutu bramy na podstawie wyników benchmarks/overhead.py.

Uruchomienie (z katalogu głównego repozytorium):
    python benchmarks/plot_overhead.py                                  # wszystkie wyniki z benchmarks/results/
    python benchmarks/plot_overhead.py wynik1.json ...                  # wskazane pliki
    python benchmarks/plot_overhead.py --compare przed_pula po_puli --names "bez puli sesji" "z pulą sesji" \
        --title "Narzut bramy MCP przed i po wprowadzeniu puli sesji"

Dla każdego pliku overhead_<label>.json powstaje overhead_<label>.png (300 DPI, do pracy dyplomowej):
wykres hantlowy z medianą opóźnienia bezpośrednio i przez bramę, połączonymi odcinkiem z podpisem
różnicy (narzutu). Tryb --compare rysuje narzut bramy z dwóch pomiarów (np. przed i po optymalizacji)
i wypisuje tabelę z wynikami w formacie Markdown.

Oś czasu jest logarytmiczna, bo wartości różnią się o kilka rzędów wielkości (od ~1 ms do ~1000 ms).
"""
import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

RESULTS_DIR = Path(__file__).resolve().parent / "results"

# Paleta zweryfikowana pod kątem daltonizmu (niebieski / pomarańczowy). Kolor nie jest jedynym
# nośnikiem informacji: serie różnią się też kształtem punktów, a wszystkie wartości są podpisane.
COLOR_DIRECT = "#257de0"
COLOR_GATEWAY = "#f47230"
COLOR_BEFORE = "#8a8a8a"
TEXT = "#1f1f1f"
TEXT_SECONDARY = "#666666"
GRID = "#e3e3e3"

TRANSPORT_NAMES = {"streamable_http": "Streamable HTTP", "sse": "SSE", "stdio": "stdio"}
SCENARIOS = ("sequential", "concurrent")
SCENARIO_TITLES = {"sequential": "Jeden klient (wywołania kolejno)", "concurrent": "{n} klientów jednocześnie"}


def format_number(value: float) -> str:
    """Liczba z polskim przecinkiem dziesiętnym: 1 miejsce po przecinku poniżej 10, dalej całość."""
    return (f"{value:.0f}" if value >= 10 else f"{value:.1f}").replace(".", ",")


def format_ms(value: float) -> str:
    return f"{format_number(value)} ms"


def load(path_or_label: str) -> tuple[Path, dict]:
    path = Path(path_or_label)
    if not path.exists():
        path = RESULTS_DIR / f"overhead_{path_or_label}.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def new_figure():
    # Szerokość ~ szerokości kolumny tekstu w pracy (A4), dzięki czemu wykres nie jest mocno pomniejszany
    plt.rcParams.update({"font.size": 9, "font.family": "DejaVu Sans"})
    return plt.subplots(1, 2, figsize=(8, 3.9), sharey=True)


def label_points(ax, y, values):
    # Wartości po zewnętrznych stronach pary punktów (mniejsza z lewej, większa z prawej),
    # dzięki czemu podpisy nie nachodzą na siebie nawet przy bardzo bliskich punktach
    low, high = sorted(values)
    ax.annotate(format_ms(low), (low, y), xytext=(-9, 0), textcoords="offset points",
                ha="right", va="center", fontsize=8, color=TEXT)
    ax.annotate(format_ms(high), (high, y), xytext=(9, 0), textcoords="offset points",
                ha="left", va="center", fontsize=8, color=TEXT)


def label_segment(ax, y, a, b, text):
    # Podpis nad odcinkiem, w połowie (na skali logarytmicznej - średnia geometryczna)
    ax.annotate(text, ((a * b) ** 0.5, y), xytext=(0, 7), textcoords="offset points",
                ha="center", va="bottom", fontsize=8.5, color=TEXT, fontweight="bold")


def style_axes(fig, axes, transports, all_values, concurrency, xlabel):
    x_min, x_max = min(all_values) / 8, max(all_values) * 8
    for ax, scenario in zip(axes, SCENARIOS):
        ax.set_xscale("log")
        ax.set_xlim(x_min, x_max)
        ax.set_ylim(-0.5, len(transports) - 0.4)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}".replace(".", ",")))
        ax.set_xlabel(xlabel, color=TEXT_SECONDARY, fontsize=8)
        ax.set_title(SCENARIO_TITLES[scenario].format(n=concurrency), fontsize=9, color=TEXT, loc="left")
        ax.grid(axis="x", color=GRID, linewidth=0.8, which="major")
        ax.set_axisbelow(True)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(GRID)
        ax.tick_params(axis="both", which="both", colors=TEXT_SECONDARY, length=0)

    axes[0].set_yticks(range(len(transports)))
    axes[0].set_yticklabels([TRANSPORT_NAMES[t] for t in reversed(transports)], color=TEXT, fontsize=9)
    axes[0].tick_params(axis="y", pad=12)
    axes[0].set_ylabel("Transport do serwera MCP", color=TEXT_SECONDARY, fontsize=8)


def finish_figure(fig, axes, title, footer, output: Path) -> Path:
    fig.suptitle(title, x=0.015, y=0.97, ha="left", fontsize=11, color=TEXT, fontweight="bold")
    fig.legend(*axes[0].get_legend_handles_labels(), loc="upper left", ncol=2, frameon=False, fontsize=8.5,
               bbox_to_anchor=(0.005, 0.92), handletextpad=0.3, columnspacing=1.5)
    fig.text(0.015, 0.015, footer, fontsize=7, color=TEXT_SECONDARY, ha="left", va="bottom", linespacing=1.5)
    fig.subplots_adjust(left=0.19, right=0.98, top=0.76, bottom=0.23, wspace=0.08)
    fig.savefig(output, dpi=300, facecolor="white")
    plt.close(fig)
    return output


CLIENT_TRANSPORT_NAMES = {"sse": "SSE", "streamable_http": "Streamable HTTP"}


def client_transport(report: dict) -> str:
    # Starsze wyniki nie zapisywały tego parametru - wtedy klient łączył się z bramą przez SSE
    return CLIENT_TRANSPORT_NAMES[report["parameters"].get("gateway_transport", "sse")]


# Wersja protokołu MCP użyta w pomiarze. Starsze wyniki nie zapisywały parametru "protocol" -
# powstały, zanim brama uzgadniała wersję przez server/discover, czyli w wersji 2025-11-25.
PROTOCOL_VERSIONS = {"auto": "2026-07-28", "legacy": "2025-11-25"}


def protocol_version(report: dict) -> str:
    return PROTOCOL_VERSIONS[report["parameters"].get("protocol", "legacy")]


def environment_line(env: dict) -> str:
    return (f"Python {env['python']}, {env['platform'].split('-')[0]}, "
            f"{env['cpu_count']} rdzeni logicznych, SDK mcp {env['mcp']}.")


def plot_result(path: Path, report: dict) -> Path:
    """Opóźnienie bezpośrednio i przez bramę dla jednego pomiaru."""
    results, params = report["results"], report["parameters"]
    transports = [t for t in TRANSPORT_NAMES if t in results]
    fig, axes = new_figure()

    for ax, scenario in zip(axes, SCENARIOS):
        for row, transport in enumerate(transports):
            y = len(transports) - 1 - row
            direct = results[transport][scenario]["direct"]["p50_ms"]
            gateway = results[transport][scenario]["gateway"]["p50_ms"]

            ax.plot([direct, gateway], [y, y], color=TEXT_SECONDARY, linewidth=2, zorder=1, solid_capstyle="round")
            ax.scatter(direct, y, s=70, color=COLOR_DIRECT, marker="o", zorder=3,
                       edgecolors="white", linewidths=2, label="bezpośrednio" if row == 0 else None)
            ax.scatter(gateway, y, s=70, color=COLOR_GATEWAY, marker="D", zorder=3,
                       edgecolors="white", linewidths=2, label="przez bramę" if row == 0 else None)
            label_points(ax, y, (direct, gateway))
            label_segment(ax, y, direct, gateway, f"+{format_ms(gateway - direct)}")

    all_values = [results[t][s][p]["p50_ms"] for t in transports for s in SCENARIOS for p in ("direct", "gateway")]
    style_axes(fig, axes, transports, all_values, params["concurrency"], "Mediana opóźnienia [ms], skala logarytmiczna")
    footer = (f"Mediana z {params['calls']} wywołań na scenariusz (po {params['warmup']} wywołaniach rozgrzewających), "
              f"klient łączy się z bramą przez {client_transport(report)}, protokół MCP {protocol_version(report)}.\n"
              f"Wszystkie procesy na jednym komputerze (localhost): {environment_line(report['environment'])}")
    return finish_figure(fig, axes, "Opóźnienie wywołania narzędzia MCP: bezpośrednio i przez bramę",
                         footer, path.with_suffix(".png"))


def overhead_ms(report: dict, transport: str, scenario: str) -> float:
    # Skala logarytmiczna wymaga wartości dodatnich - narzut poniżej 0,05 ms (szum pomiaru) przycinamy
    return max(report["results"][transport][scenario]["overhead"]["p50_ms"], 0.05)


def plot_comparison(before: dict, after: dict, names: tuple[str, str], title: str, output: Path) -> Path:
    """Narzut bramy z dwóch pomiarów (np. przed i po optymalizacji) dla każdego transportu."""
    transports = [t for t in TRANSPORT_NAMES if t in before["results"] and t in after["results"]]
    fig, axes = new_figure()

    for ax, scenario in zip(axes, SCENARIOS):
        for row, transport in enumerate(transports):
            y = len(transports) - 1 - row
            old = overhead_ms(before, transport, scenario)
            new = overhead_ms(after, transport, scenario)

            ax.plot([old, new], [y, y], color=TEXT_SECONDARY, linewidth=2, zorder=1, solid_capstyle="round")
            ax.scatter(old, y, s=60, color="white", marker="D", zorder=3, edgecolors=COLOR_BEFORE, linewidths=1.8,
                       label=names[0] if row == 0 else None)
            ax.scatter(new, y, s=70, color=COLOR_GATEWAY, marker="D", zorder=3, edgecolors="white", linewidths=2,
                       label=names[1] if row == 0 else None)
            label_points(ax, y, (old, new))
            ratio = old / new
            label_segment(ax, y, old, new, f"{format_number(ratio)}× mniej" if ratio >= 1
                          else f"{format_number(1 / ratio)}× więcej")

    all_values = [overhead_ms(r, t, s) for r in (before, after) for t in transports for s in SCENARIOS]
    params = after["parameters"]
    style_axes(fig, axes, transports, all_values, params["concurrency"], "Narzut bramy [ms], skala logarytmiczna")
    footer = ("Narzut = mediana opóźnienia przez bramę − mediana opóźnienia bezpośrednio (ten sam serwer i transport), "
              f"{params['calls']} wywołań na scenariusz.\n"
              f"Oba pomiary na tym samym komputerze (localhost): {environment_line(after['environment'])}")
    return finish_figure(fig, axes, title, footer, output)


def comparison_table(before: dict, after: dict, names: tuple[str, str]) -> str:
    """Tabela Markdown: narzut (mediana) i przepustowość bramy w obu pomiarach."""
    lines = [
        f"| Transport | Scenariusz | Narzut ({names[0]}) | Narzut ({names[1]}) "
        f"| Przepustowość bramy ({names[0]}) | Przepustowość bramy ({names[1]}) |",
        "|---|---|---|---|---|---|",
    ]
    for transport in TRANSPORT_NAMES:
        if transport not in before["results"] or transport not in after["results"]:
            continue
        for scenario in SCENARIOS:
            row = [TRANSPORT_NAMES[transport], SCENARIO_TITLES[scenario].format(n=after["parameters"]["concurrency"])]
            row += [f"+{format_ms(r['results'][transport][scenario]['overhead']['p50_ms'])}" for r in (before, after)]
            row += [
                f"{format_number(r['results'][transport][scenario]['gateway']['throughput_rps'])} wywołań/s"
                if scenario == "concurrent" else "–"
                for r in (before, after)
            ]
            lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", help="pliki wyników (domyślnie wszystkie z benchmarks/results/)")
    parser.add_argument("--compare", nargs=2, metavar=("PRZED", "PO"),
                        help="porównaj dwa pomiary (etykiety albo ścieżki plików)")
    parser.add_argument("--names", nargs=2, metavar=("NAZWA_PRZED", "NAZWA_PO"),
                        help="nazwy pomiarów w legendzie porównania (domyślnie etykiety)")
    parser.add_argument("--title", default="Narzut bramy MCP: porównanie pomiarów", help="tytuł wykresu porównania")
    args = parser.parse_args()

    if args.compare:
        (_, before), (_, after) = (load(x) for x in args.compare)
        names = tuple(args.names) if args.names else (before["label"], after["label"])
        output = RESULTS_DIR / f"porownanie_{before['label']}_vs_{after['label']}.png"
        print(f"Zapisano {plot_comparison(before, after, names, args.title, output)}\n")
        print(comparison_table(before, after, names))
        return

    paths = [Path(p) for p in args.files] or sorted(RESULTS_DIR.glob("overhead_*.json"))
    if not paths:
        parser.exit(1, "Brak wyników - najpierw uruchom: python benchmarks/overhead.py --label <nazwa>\n")
    for path in paths:
        print(f"Zapisano {plot_result(*load(str(path)))}")


if __name__ == "__main__":
    main()

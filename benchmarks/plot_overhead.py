"""Wykresy narzutu bramy na podstawie wyników benchmarks/overhead.py.

Uruchomienie (z katalogu głównego repozytorium):
    python benchmarks/plot_overhead.py                      # wszystkie pliki z benchmarks/results/
    python benchmarks/plot_overhead.py wynik1.json ...      # wskazane pliki

Dla każdego pliku overhead_<label>.json powstaje overhead_<label>.png (300 DPI, do pracy dyplomowej).
Wykres hantlowy: dla każdego transportu dwa punkty - mediana opóźnienia bezpośrednio i przez bramę -
połączone odcinkiem z podpisem różnicy (narzutu). Oś czasu jest logarytmiczna, bo wartości
różnią się o kilka rzędów wielkości (od ~1 ms do ~1000 ms).
"""
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

RESULTS_DIR = Path(__file__).resolve().parent / "results"

# Paleta zweryfikowana pod kątem daltonizmu (niebieski / pomarańczowy). Kolor nie jest jedynym
# nośnikiem informacji: punkty bramy mają inny kształt, a wszystkie wartości są podpisane.
COLOR_DIRECT = "#257de0"
COLOR_GATEWAY = "#f47230"
TEXT = "#1f1f1f"
TEXT_SECONDARY = "#666666"
GRID = "#e3e3e3"

TRANSPORT_NAMES = {"streamable_http": "Streamable HTTP", "sse": "SSE", "stdio": "stdio"}
SCENARIO_TITLES = {"sequential": "Jeden klient (wywołania kolejno)", "concurrent": "{n} klientów jednocześnie"}


def format_ms(value: float) -> str:
    return f"{value:.0f} ms" if value >= 10 else f"{value:.1f} ms"


def plot_result(path: Path) -> Path:
    report = json.loads(path.read_text(encoding="utf-8"))
    results = report["results"]
    params = report["parameters"]
    env = report["environment"]
    transports = [t for t in TRANSPORT_NAMES if t in results]

    # Szerokość ~ szerokości kolumny tekstu w pracy (A4), dzięki czemu wykres nie jest mocno pomniejszany
    plt.rcParams.update({"font.size": 9, "font.family": "DejaVu Sans"})
    fig, axes = plt.subplots(1, 2, figsize=(8, 3.9), sharey=True)

    all_values = [
        results[t][s][p]["p50_ms"] for t in transports for s in ("sequential", "concurrent") for p in ("direct", "gateway")
    ]
    x_min, x_max = min(all_values) / 2.5, max(all_values) * 3

    for ax, scenario in zip(axes, ("sequential", "concurrent")):
        for row, transport in enumerate(transports):
            y = len(transports) - 1 - row
            direct = results[transport][scenario]["direct"]["p50_ms"]
            gateway = results[transport][scenario]["gateway"]["p50_ms"]

            ax.plot([direct, gateway], [y, y], color=TEXT_SECONDARY, linewidth=2, zorder=1, solid_capstyle="round")
            ax.scatter(direct, y, s=70, color=COLOR_DIRECT, marker="o", zorder=3,
                       edgecolors="white", linewidths=2, label="bezpośrednio" if row == 0 else None)
            ax.scatter(gateway, y, s=70, color=COLOR_GATEWAY, marker="D", zorder=3,
                       edgecolors="white", linewidths=2, label="przez bramę" if row == 0 else None)

            ax.annotate(format_ms(direct), (direct, y), xytext=(0, -10), textcoords="offset points",
                        ha="center", va="top", fontsize=8, color=TEXT)
            ax.annotate(format_ms(gateway), (gateway, y), xytext=(0, -10), textcoords="offset points",
                        ha="center", va="top", fontsize=8, color=TEXT)
            # Narzut bramy nad odcinkiem, w połowie (na skali logarytmicznej - średnia geometryczna)
            ax.annotate(f"+{format_ms(gateway - direct)}", ((direct * gateway) ** 0.5, y), xytext=(0, 7),
                        textcoords="offset points", ha="center", va="bottom", fontsize=8.5,
                        color=TEXT, fontweight="bold")

        ax.set_xscale("log")
        ax.set_xlim(x_min, x_max)
        ax.set_ylim(-0.7, len(transports) - 0.4)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
        ax.set_xlabel("Mediana opóźnienia [ms], skala logarytmiczna", color=TEXT_SECONDARY, fontsize=8)
        ax.set_title(SCENARIO_TITLES[scenario].format(n=params["concurrency"]), fontsize=9, color=TEXT, loc="left")
        ax.grid(axis="x", color=GRID, linewidth=0.8, which="major")
        ax.set_axisbelow(True)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(GRID)
        ax.tick_params(axis="both", which="both", colors=TEXT_SECONDARY, length=0)

    axes[0].set_yticks(range(len(transports)))
    axes[0].set_yticklabels([TRANSPORT_NAMES[t] for t in reversed(transports)], color=TEXT, fontsize=9)
    axes[0].set_ylabel("Transport do serwera MCP", color=TEXT_SECONDARY, fontsize=8)

    fig.suptitle("Opóźnienie wywołania narzędzia MCP: bezpośrednio i przez bramę",
                 x=0.015, y=0.97, ha="left", fontsize=11, color=TEXT, fontweight="bold")
    fig.legend(*axes[0].get_legend_handles_labels(), loc="upper left", ncol=2, frameon=False, fontsize=8.5,
               bbox_to_anchor=(0.005, 0.92), handletextpad=0.3, columnspacing=1.5)
    fig.text(0.015, 0.015,
             f"Mediana z {params['calls']} wywołań na scenariusz (po {params['warmup']} wywołaniach rozgrzewających).\n"
             f"Wszystkie procesy na jednym komputerze (localhost): Python {env['python']}, "
             f"{env['platform'].split('-')[0]}, {env['cpu_count']} rdzeni logicznych, SDK mcp {env['mcp']}.",
             fontsize=7, color=TEXT_SECONDARY, ha="left", va="bottom", linespacing=1.5)
    fig.subplots_adjust(left=0.19, right=0.98, top=0.76, bottom=0.23, wspace=0.08)

    output = path.with_suffix(".png")
    fig.savefig(output, dpi=300, facecolor="white")
    plt.close(fig)
    return output


def main():
    paths = [Path(p) for p in sys.argv[1:]] or sorted(RESULTS_DIR.glob("overhead_*.json"))
    if not paths:
        sys.exit("Brak wyników - najpierw uruchom: python benchmarks/overhead.py --label <nazwa>")
    for path in paths:
        print(f"Zapisano {plot_result(path)}")


if __name__ == "__main__":
    main()

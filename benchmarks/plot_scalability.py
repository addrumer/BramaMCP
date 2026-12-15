"""Wykresy skalowalności bramy na podstawie wyników benchmarks/scalability.py.

Uruchomienie (z katalogu głównego repozytorium):
    python benchmarks/plot_scalability.py                  # najnowszy plik scalability_*.json
    python benchmarks/plot_scalability.py wynik.json       # wskazany plik

Powstają dwa wykresy PNG (300 DPI) obok pliku wyników i tabele Markdown na wyjściu:
  - <plik>_servers.png - opóźnienie tools/list i tools/call w zależności od liczby serwerów MCP
    (z pamięcią podręczną list narzędzi i bez niej),
  - <plik>_clients.png - przepustowość i opóźnienie w zależności od liczby klientów i instancji bramy.
"""
import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

RESULTS_DIR = Path(__file__).resolve().parent / "results"

# Paleta zweryfikowana pod kątem daltonizmu; serie różnią się też kształtem punktów i mają podpisy
SERIES_COLORS = ["#257de0", "#f47230", "#00b894"]
SERIES_MARKERS = ["o", "D", "s"]
REFERENCE = "#8a8a8a"
TEXT = "#1f1f1f"
TEXT_SECONDARY = "#666666"
GRID = "#e3e3e3"


def format_number(value: float) -> str:
    return (f"{value:.0f}" if value >= 10 else f"{value:.1f}").replace(".", ",")


def style(ax, xlabel: str, ylabel: str, xticks):
    ax.set_xlabel(xlabel, color=TEXT_SECONDARY, fontsize=8)
    ax.set_ylabel(ylabel, color=TEXT_SECONDARY, fontsize=8)
    ax.set_xticks(xticks)
    ax.set_ylim(bottom=0)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(axis="both", colors=TEXT_SECONDARY, length=0, labelsize=8)
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"{v:g}".replace(".", ",")))


def line(ax, xs, ys, index: int, label: str, end_label: str):
    ax.plot(xs, ys, color=SERIES_COLORS[index], linewidth=2, marker=SERIES_MARKERS[index], markersize=6,
            markeredgecolor="white", markeredgewidth=1.5, label=label, zorder=3)
    # Podpis wartości przy ostatnim punkcie serii
    ax.annotate(end_label, (xs[-1], ys[-1]), xytext=(7, 0), textcoords="offset points",
                ha="left", va="center", fontsize=8, color=TEXT)


def protocol_version(report: dict) -> str:
    # Starsze wyniki nie zapisywały parametru "protocol" - powstały w wersji 2025-11-25
    return {"auto": "2026-07-28", "legacy": "2025-11-25"}[report["parameters"].get("protocol", "legacy")]


def footer_text(report: dict, first_line: str) -> str:
    env = report["environment"]
    return (f"{first_line}\nWszystkie procesy na jednym komputerze (localhost): Python {env['python']}, "
            f"{env['platform'].split('-')[0]}, {env['cpu_count']} rdzeni logicznych, SDK mcp {env['mcp']}.")


def finish(fig, title: str, footer: str, output: Path, legend_ax) -> Path:
    plt.rcParams.update({"font.family": "DejaVu Sans"})
    fig.suptitle(title, x=0.015, y=0.97, ha="left", fontsize=11, color=TEXT, fontweight="bold")
    fig.legend(*legend_ax.get_legend_handles_labels(), loc="upper left", ncol=4, frameon=False, fontsize=8.5,
               bbox_to_anchor=(0.005, 0.92), handletextpad=0.4, columnspacing=1.5)
    fig.text(0.015, 0.015, footer, fontsize=7, color=TEXT_SECONDARY, ha="left", va="bottom", linespacing=1.5)
    fig.savefig(output, dpi=300, facecolor="white")
    plt.close(fig)
    return output


VARIANT_NAMES = {"cache": "z pamięcią podręczną list narzędzi", "no_cache": "bez pamięci podręcznej"}
VARIANT_ORDER = ["cache", "no_cache"]


def server_variants(data: dict) -> dict:
    """Warianty eksperymentu servers. Starsze wyniki (sprzed pamięci podręcznej) miały jedną serię."""
    if "variants" in data:
        return {v: data["variants"][v]["points"] for v in VARIANT_ORDER if v in data["variants"]}
    return {"no_cache": data["points"]}


def plot_servers(report: dict, output: Path) -> Path:
    data = report["results"]["servers"]
    variants = server_variants(data)
    direct = data["direct_tools_list"]["p50_ms"]

    plt.rcParams.update({"font.family": "DejaVu Sans"})
    fig, (ax_list, ax_call) = plt.subplots(1, 2, figsize=(8, 3.9), sharey=True)
    for ax, key in ((ax_list, "tools_list"), (ax_call, "tools_call")):
        for variant, points in variants.items():
            index = VARIANT_ORDER.index(variant)
            xs = [p["servers"] for p in points]
            ys = [p[key]["p50_ms"] for p in points]
            line(ax, xs, ys, index, VARIANT_NAMES[variant], f"{format_number(ys[-1])} ms")
    ax_list.axhline(direct, color=REFERENCE, linewidth=1.2, linestyle="--", zorder=2,
                    label="tools/list bezpośrednio do 1 serwera")

    xs = sorted({p["servers"] for points in variants.values() for p in points})
    style(ax_list, "Liczba serwerów MCP w bramie", "Mediana opóźnienia [ms]", xs)
    style(ax_call, "Liczba serwerów MCP w bramie", "", xs)
    for ax, title in ((ax_list, "tools/list (lista narzędzi)"), (ax_call, "tools/call (wywołanie narzędzia)")):
        ax.set_xlim(0, xs[-1] * 1.2)
        ax.set_title(title, fontsize=9, color=TEXT, loc="left")
    fig.subplots_adjust(left=0.09, right=0.97, top=0.74, bottom=0.25, wspace=0.12)

    params = report["parameters"]
    footer = footer_text(report, f"Mediana z {params['calls']} żądań na punkt, protokół MCP {protocol_version(report)}. Serwery "
                                 "(Streamable HTTP) dodawane w trakcie działania bramy przez API administracyjne.")
    return finish(fig, "Opóźnienie bramy MCP w zależności od liczby serwerów", footer, output, ax_list)


def plot_clients(report: dict, output: Path) -> Path:
    points = report["results"]["clients"]["points"]
    instance_counts = sorted({p["instances"] for p in points})

    plt.rcParams.update({"font.family": "DejaVu Sans"})
    fig, (ax_rps, ax_lat) = plt.subplots(1, 2, figsize=(8, 3.9))
    for index, instances in enumerate(instance_counts):
        series = sorted((p for p in points if p["instances"] == instances), key=lambda p: p["clients"])
        xs = [p["clients"] for p in series]
        rps = [p["throughput_rps"] for p in series]
        p50 = [p["p50_ms"] for p in series]
        label = f"{instances} {'instancja' if instances == 1 else 'instancje'} bramy"
        line(ax_rps, xs, rps, index, label, format_number(rps[-1]))
        line(ax_lat, xs, p50, index, label, f"{format_number(p50[-1])} ms")

    xs = sorted({p["clients"] for p in points})
    style(ax_rps, "Liczba jednoczesnych klientów", "Przepustowość [wywołań/s]", xs)
    style(ax_lat, "Liczba jednoczesnych klientów", "Mediana opóźnienia [ms]", xs)
    for ax, title in ((ax_rps, "Przepustowość"), (ax_lat, "Opóźnienie wywołania")):
        ax.set_xlim(0, xs[-1] * 1.18)
        ax.set_title(title, fontsize=9, color=TEXT, loc="left")
    fig.subplots_adjust(left=0.09, right=0.97, top=0.74, bottom=0.29, wspace=0.3)

    params = report["parameters"]
    footer = footer_text(report, f"Co najmniej {params['min_calls']} wywołań na punkt ({params['calls_per_client']}+ na klienta), "
                                 f"protokół MCP {protocol_version(report)}.\nKażda instancja ma własny serwer stdio; "
                                 "klienci przydzielani do instancji po kolei, przez /mcp.")
    return finish(fig, "Skalowanie bramy MCP: liczba klientów i liczba instancji", footer, output, ax_rps)


def tables(report: dict) -> str:
    lines = []
    if "servers" in report["results"]:
        data = report["results"]["servers"]
        variants = server_variants(data)
        header = ["Serwery MCP"]
        for key in ("tools/list", "tools/call"):
            header += [f"{key} {VARIANT_NAMES[v]} (p50)" for v in variants]
        lines += ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        for row, count in enumerate(p["servers"] for p in next(iter(variants.values()))):
            cells = [str(count)]
            for key in ("tools_list", "tools_call"):
                cells += [f"{format_number(points[row][key]['p50_ms'])} ms" for points in variants.values()]
            lines.append("| " + " | ".join(cells) + " |")
        lines += [f"\ntools/list bezpośrednio do jednego serwera: {format_number(data['direct_tools_list']['p50_ms'])} ms "
                  "(mediana)\n"]
    if "clients" in report["results"]:
        lines += ["| Instancje bramy | Klienci | Przepustowość | Opóźnienie p50 | Opóźnienie p95 |",
                  "|---|---|---|---|---|"]
        for p in report["results"]["clients"]["points"]:
            lines.append(f"| {p['instances']} | {p['clients']} | {format_number(p['throughput_rps'])} wywołań/s "
                         f"| {format_number(p['p50_ms'])} ms | {format_number(p['p95_ms'])} ms |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", nargs="?", help="plik wyników (domyślnie najnowszy scalability_*.json)")
    args = parser.parse_args()

    if args.file:
        path = Path(args.file)
    else:
        candidates = sorted(RESULTS_DIR.glob("scalability_*.json"), key=lambda p: p.stat().st_mtime)
        if not candidates:
            parser.exit(1, "Brak wyników - najpierw uruchom: python benchmarks/scalability.py --label <nazwa>\n")
        path = candidates[-1]

    report = json.loads(path.read_text(encoding="utf-8"))
    if "servers" in report["results"]:
        print(f"Zapisano {plot_servers(report, path.with_name(path.stem + '_servers.png'))}")
    if "clients" in report["results"]:
        print(f"Zapisano {plot_clients(report, path.with_name(path.stem + '_clients.png'))}")
    print()
    print(tables(report))


if __name__ == "__main__":
    main()

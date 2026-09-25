import json
import matplotlib.pyplot as plt
import os

# Skrypt generujący wykresy słupkowe opóźnień (latency) z wyników testów obciążeniowych.
# Przygotowany pod kątem generowania materiałów graficznych do pracy inżynierskiej (300 DPI).

def generate_plots():
    """Generuje wykres słupkowy opóźnień na podstawie pliku benchmarks/results.json."""
    results_path = os.path.join(os.path.dirname(__file__), 'results.json')
    if not os.path.exists(results_path):
        print(f"Błąd: Nie znaleziono pliku {results_path}.")
        return

    with open(results_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    # Metryki opóźnień do wizualizacji
    metrics = ['Średnia (Avg)', 'Mediana (p50)', '95. percentyl (p95)']
    values = [
        data.get('avg_latency_ms', 0),
        data.get('p50_latency_ms', 0),
        data.get('p95_latency_ms', 0)
    ]

    # Używamy czystego, jasnego motywu
    try:
        plt.style.use('seaborn-v0_8-whitegrid')
    except:
        pass # Styl domyślny w razie braku seaborn

    fig, ax = plt.subplots(figsize=(8, 6))

    # Generowanie słupków
    colors = ['#4C72B0', '#55A868', '#C44E52']
    bars = ax.bar(metrics, values, color=colors, width=0.5, zorder=3)

    # Aesthetics
    ax.set_title('Wydajność Bramy MCP: Opóźnienia Żądań', fontsize=16, pad=20, fontweight='bold')
    ax.set_ylabel('Opóźnienie [ms]', fontsize=12, fontweight='bold')
    
    # Give some headroom for the labels above the bars
    max_val = max(values) if values else 1
    ax.set_ylim(0, max_val * 1.25 if max_val > 0 else 10)
    
    # Grid
    ax.grid(axis='y', linestyle='--', alpha=0.7, zorder=0)

    # Data labels on top of bars
    for bar in bars:
        height = bar.get_height()
        ax.annotate(f'{height:.2f} ms',
                    xy=(bar.get_x() + bar.get_width() / 2, height),
                    xytext=(0, 5),  # 5 points vertical offset
                    textcoords="offset points",
                    ha='center', va='bottom', fontsize=11, fontweight='bold')

    # Add subtitle with load test parameters
    plt.figtext(0.5, 0.01, f"Parametry testu: {data.get('total_requests', 0)} zapytań (współbieżność: {data.get('concurrency', 0)})", 
                ha="center", fontsize=10, style='italic', color='gray')

    plt.tight_layout()
    # Adjust layout to fit subtitle
    plt.subplots_adjust(bottom=0.1)
    
    # Save chart
    output_path = os.path.join(os.path.dirname(__file__), 'latency_chart.png')
    plt.savefig(output_path, dpi=300, bbox_inches='tight')
    print(f"Wykres pomyślnie wygenerowany i zapisany w: {output_path}")

if __name__ == '__main__':
    generate_plots()

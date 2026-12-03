"""
Publication-Quality Figure Generator for MLSys / OSDI / SoCC
Generates vector charts comparing TAP-Scale with SOTA Baselines over Azure Traces.
"""

import json
import os
import matplotlib.pyplot as plt
import numpy as np

base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
results_json = os.path.join(base_dir, "results", "azure_trace_comparison.json")

if not os.path.exists(results_json):
    print("Run run_trace_eval.py first.")
    exit(1)

with open(results_json) as fp:
    data = json.load(fp)

strategies = [d["strategy"].split(".")[1].split("(")[0].strip() for d in data]
slo_violations = [d["slo_violation_rate_pct"] for d in data]
p95_ttfts = [d["p95_ttft_ms"] / 1000.0 for d in data] # in seconds
gpu_hours = [d["total_gpu_hours"] for d in data]

fig_dir = os.path.join(base_dir, "results", "figures")
os.makedirs(fig_dir, exist_ok=True)

# Plot 1: SLO Violation Rate Comparison
plt.style.use('seaborn-v0_8-whitegrid' if 'seaborn-v0_8-whitegrid' in plt.style.available else 'default')
fig, ax1 = plt.subplots(figsize=(8, 4.5))

colors = ['#d95f02', '#7570b3', '#e7298a', '#1b9e77']
bars = ax1.bar(strategies, slo_violations, color=colors, width=0.55, edgecolor='black', linewidth=1.2)
ax1.set_ylabel('SLO Violation Rate (% of requests > 2.0s TTFT)', fontsize=12, fontweight='bold')
ax1.set_title('Azure Production Trace: SLO Violation Rate Across Autoscalers', fontsize=13, fontweight='bold')
ax1.set_ylim(0, 105)

for bar in bars:
    yval = bar.get_height()
    ax1.text(bar.get_x() + bar.get_width()/2.0, yval + 2, f"{yval:.1f}%", ha='center', va='bottom', fontsize=11, fontweight='bold')

plt.xticks(rotation=15, ha='right', fontsize=11)
plt.tight_layout()
out_fig1 = os.path.join(fig_dir, "fig1_slo_violation_rate.png")
plt.savefig(out_fig1, dpi=300)
plt.close()
print(f"Figure 1 saved to: {out_fig1}")

# Plot 2: P95 TTFT vs GPU Hours Tradeoff
fig, ax2 = plt.subplots(figsize=(8, 4.5))
for i, name in enumerate(strategies):
    ax2.scatter(gpu_hours[i], p95_ttfts[i], color=colors[i], s=180, edgecolors='black', linewidth=1.5, zorder=5)
    ax2.annotate(name, (gpu_hours[i], p95_ttfts[i]), textcoords="offset points", xytext=(8, -4), fontsize=10, fontweight='bold')

ax2.set_xlabel('Resource Consumption (GPU-Hours)', fontsize=12, fontweight='bold')
ax2.set_ylabel('Tail Latency P95 TTFT (seconds)', fontsize=12, fontweight='bold')
ax2.set_title('Tail Latency vs. GPU-Hour Cost Tradeoff Curve', fontsize=13, fontweight='bold')
plt.tight_layout()
out_fig2 = os.path.join(fig_dir, "fig2_tradeoff_curve.png")
plt.savefig(out_fig2, dpi=300)
plt.close()
print(f"Figure 2 saved to: {out_fig2}")

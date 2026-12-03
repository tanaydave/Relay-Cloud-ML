"""
Trace-Driven Comparative Evaluation Runner:
Executes the Microsoft Azure LLM Inference Trace dataset across:
1. Kubernetes HPA (CPU-based)
2. CNCF KEDA (Queue-based)
3. Target-RPS (Serverless-based)
4. TAP-Scale (Our proposed Token-Aware & Predictive Controller)
"""

import json
import os
import sqlite3
import sys

# Add parent directory
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from controller.baselines import KubernetesHPA, KEDAScaledObject, TargetRPSAutoscaler
from controller.tap_controller import TAPScaleController
from simulation.sim_engine import LLMClusterSimulator


def load_trace_from_db(db_path: str, limit: int = 3000):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("""
        SELECT request_id, timestamp_offset_ms, prompt_tokens, max_decode_tokens, actual_output_tokens, task_type
        FROM trace_requests ORDER BY timestamp_offset_ms ASC LIMIT ?
    """, (limit,))
    rows = cur.fetchall()
    conn.close()
    
    return [
        {
            "request_id": r[0],
            "timestamp_offset_ms": r[1],
            "prompt_tokens": r[2],
            "max_decode_tokens": r[3],
            "actual_output_tokens": r[4],
            "task_type": r[5]
        }
        for r in rows
    ]


def main():
    base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    db_path = os.path.join(base_dir, "datasets", "traces.db")
    
    if not os.path.exists(db_path):
        print(f"Error: Trace DB not found at {db_path}. Run download_traces.py first.")
        sys.exit(1)
        
    trace_data = load_trace_from_db(db_path, limit=3500)
    print(f"Loaded {len(trace_data)} production queries from Azure Trace DB.")
    
    strategies = {
        "1. Kubernetes HPA (CPU Target 60%)": KubernetesHPA(target_cpu_percent=60.0, min_replicas=1, max_replicas=5),
        "2. CNCF KEDA (Queue Threshold T=5)": KEDAScaledObject(queue_threshold=5.0, min_replicas=1, max_replicas=5),
        "3. Serverless RPS (Target 25 req/s)": TargetRPSAutoscaler(target_rps_per_replica=25.0, min_replicas=1, max_replicas=5),
        "4. TAP-Scale (Our Proposed Controller)": TAPScaleController(min_replicas=1, max_replicas=5, t_cold_s=60.0)
    }
    
    results = []
    print("\n" + "=" * 80)
    print("Executing Trace Replay Across SOTA Autoscalers (NVIDIA A100 Profile)...")
    print("=" * 80)
    
    for name, controller in strategies.items():
        sim = LLMClusterSimulator(autoscaler=controller, t_cold_s=60.0)
        res = sim.run_trace(trace_data, step_s=1.0)
        res["strategy"] = name
        results.append(res)
        print(f"[{name}] Done!")
        
    print("\n" + "=" * 90)
    print(f"{'Autoscaler Strategy':<38} | {'SLO Viol. %':<12} | {'p95 TTFT':<12} | {'p99 TTFT':<12} | {'GPU Hours':<10}")
    print("-" * 90)
    for r in results:
        print(f"{r['strategy']:<38} | {r['slo_violation_rate_pct']:<11}% | {r['p95_ttft_ms']:<9} ms | {r['p99_ttft_ms']:<9} ms | {r['total_gpu_hours']:<10}")
    print("=" * 90)
    
    # Save results to json
    out_file = os.path.join(base_dir, "results", "azure_trace_comparison.json")
    os.makedirs(os.path.dirname(out_file), exist_ok=True)
    with open(out_file, "w") as fp:
        json.dump(results, fp, indent=2)
    print(f"\nDetailed evaluation results saved to: {out_file}")


if __name__ == "__main__":
    main()

"""
Trace Generator & Ingestion Module for TAP-Scale
Generates canonical timestamped traces adhering to the Microsoft Azure LLM Inference Trace
(SOSP '24) distribution, synthesizing Poisson arrivals, prompt bursts, and token distributions.
"""

import argparse
import json
import math
import os
import random
import sqlite3
import time
from typing import Dict, List


def generate_azure_synthetic_trace(num_requests: int = 5000, avg_rps: float = 15.0, burstiness: float = 2.5) -> List[Dict]:
    print(f"[Trace Gen] Generating {num_requests} requests (Base RPS: {avg_rps}, Burst Factor: {burstiness})...")
    random.seed(42)
    requests = []
    
    current_time_ms = 0.0
    task_profiles = [
        {"type": "chat_short", "prompt_mu": 120, "prompt_sigma": 40, "out_mu": 64, "out_sigma": 20, "weight": 0.45},
        {"type": "coding_medium", "prompt_mu": 600, "prompt_sigma": 180, "out_mu": 256, "out_sigma": 80, "weight": 0.35},
        {"type": "doc_summary_long", "prompt_mu": 1800, "prompt_sigma": 450, "out_mu": 512, "out_sigma": 150, "weight": 0.20},
    ]
    
    for i in range(num_requests):
        # Simulate time-varying burstiness (Poisson process with time-varying lambda)
        diurnal_factor = 1.0 + 0.8 * math.sin(2 * math.pi * (i / num_requests))
        is_microburst = (random.random() < 0.08)
        burst_multiplier = burstiness if is_microburst else 1.0
        
        effective_rps = max(avg_rps * diurnal_factor * burst_multiplier, 0.5)
        # Inter-arrival time (exponential distribution)
        delta_ms = (random.expovariate(effective_rps) * 1000.0)
        current_time_ms += delta_ms
        
        # Sample task
        profile = random.choices(task_profiles, weights=[p["weight"] for p in task_profiles])[0]
        prompt_len = max(int(random.gauss(profile["prompt_mu"], profile["prompt_sigma"])), 16)
        out_len = max(int(random.gauss(profile["out_mu"], profile["out_sigma"])), 16)
        
        req = {
            "request_id": f"az_{i+1:06d}",
            "timestamp_offset_ms": round(current_time_ms, 2),
            "prompt_tokens": prompt_len,
            "max_decode_tokens": out_len,
            "actual_output_tokens": min(out_len, int(out_len * random.uniform(0.7, 1.0))),
            "task_type": profile["type"]
        }
        requests.append(req)
        
    return requests


def save_to_sqlite(requests: List[Dict], db_path: str):
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS trace_requests")
    cur.execute("""
        CREATE TABLE trace_requests (
            request_id TEXT PRIMARY KEY,
            timestamp_offset_ms REAL,
            prompt_tokens INTEGER,
            max_decode_tokens INTEGER,
            actual_output_tokens INTEGER,
            task_type TEXT
        )
    """)
    cur.execute("CREATE INDEX idx_timestamp ON trace_requests(timestamp_offset_ms)")
    
    rows = [
        (r["request_id"], r["timestamp_offset_ms"], r["prompt_tokens"], 
         r["max_decode_tokens"], r["actual_output_tokens"], r["task_type"])
        for r in requests
    ]
    cur.executemany("INSERT INTO trace_requests VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    print(f"[Trace DB] Saved {len(requests)} timestamped records to {db_path}")


def main():
    parser = argparse.ArgumentParser(description="Generate timestamped Azure LLM trace DB")
    parser.add_argument("--num-requests", type=int, default=5000, help="Number of trace queries")
    parser.add_argument("--rps", type=float, default=15.0, help="Mean request rate")
    args = parser.parse_args()
    
    base_dir = os.path.dirname(__file__)
    trace_data = generate_azure_synthetic_trace(num_requests=args.num_requests, avg_rps=args.rps)
    
    json_path = os.path.join(base_dir, "azure_trace_sample.json")
    with open(json_path, "w") as fp:
        json.dump(trace_data[:100], fp, indent=2)
    print(f"[Trace JSON] Exported sample preview to {json_path}")
    
    db_path = os.path.join(base_dir, "traces.db")
    save_to_sqlite(trace_data, db_path)


if __name__ == "__main__":
    main()

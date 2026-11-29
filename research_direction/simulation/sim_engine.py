"""
Trace-Driven Discrete-Event Simulator for LLM Serving Clusters
Enables evaluating TAP-Scale against HPA, KEDA, and RPS baselines over thousands
of timestamped requests without requiring hundreds of real physical cloud GPUs.
Calibrated using empirical execution numbers from NYU HPC Burst A100 benchmarks.
"""

import argparse
import json
import os
import sqlite3
import sys
from typing import Dict, List

# Add parent directory to path for imports
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from controller.baselines import KubernetesHPA, KEDAScaledObject, TargetRPSAutoscaler
from controller.tap_controller import TAPScaleController


class LLMClusterSimulator:
    def __init__(
        self,
        autoscaler,
        t_cold_s: float = 60.0,
        tokens_per_sec_per_gpu: float = 1200.0,  # NVIDIA A100 empirically measured throughput
        kv_blocks_per_gpu: int = 2500,           # ~40,000 token capacity in VRAM
        slo_ttft_threshold_s: float = 2.0,
    ):
        self.autoscaler = autoscaler
        self.t_cold_s = t_cold_s
        self.tps_per_gpu = tokens_per_sec_per_gpu
        self.blocks_per_gpu = kv_blocks_per_gpu
        self.slo_ttft_s = slo_ttft_threshold_s

        self.current_time_s = 0.0
        self.ready_replicas = 1
        self.provisioning_queue = []  # list of ready_timestamp_s

        self.in_flight_requests = []  # list of req objects
        self.waiting_queue = []

        # Metrics collection
        self.completed_requests = []
        self.timeseries = []

    def process_arrivals_up_to(self, new_time_s: float, trace_stream: List[Dict]):
        while trace_stream and (trace_stream[0]["timestamp_offset_ms"] / 1000.0) <= new_time_s:
            req = trace_stream.pop(0)
            req["arrival_s"] = req["timestamp_offset_ms"] / 1000.0
            req["start_exec_s"] = None
            req["finish_s"] = None
            self.waiting_queue.append(req)

    def advance_time(self, step_s: float, trace_stream: List[Dict]):
        target_time_s = self.current_time_s + step_s

        # 1. Ingest arriving requests from trace
        self.process_arrivals_up_to(target_time_s, trace_stream)

        # 2. Check completed cloud provisioning events (cold starts)
        remaining_prov = []
        for ready_t in self.provisioning_queue:
            if ready_t <= target_time_s:
                self.ready_replicas += 1
            else:
                remaining_prov.append(ready_t)
        self.provisioning_queue = remaining_prov

        # 3. Schedule waiting requests onto available replicas
        # Max concurrent decode sessions per A100 is bounded by KV blocks
        max_concurrent_tokens = self.ready_replicas * (self.blocks_per_gpu * 16)
        current_allocated_tokens = sum(r["prompt_tokens"] + r["actual_output_tokens"] for r in self.in_flight_requests)

        admitted_queue = []
        for req in self.waiting_queue:
            needed = req["prompt_tokens"] + req["actual_output_tokens"]
            if current_allocated_tokens + needed <= max_concurrent_tokens:
                req["start_exec_s"] = target_time_s
                # Compute TTFT: time from arrival to start of execution + prompt prefill time
                prefill_time = req["prompt_tokens"] / (self.tps_per_gpu * self.ready_replicas)
                req["ttft_s"] = (req["start_exec_s"] - req["arrival_s"]) + prefill_time
                decode_time = req["actual_output_tokens"] / (self.tps_per_gpu / 16.0) # per-token decode rate
                req["finish_s"] = req["start_exec_s"] + prefill_time + decode_time
                self.in_flight_requests.append(req)
                current_allocated_tokens += needed
            else:
                admitted_queue.append(req)
        self.waiting_queue = admitted_queue

        # 4. Retire finished requests
        still_running = []
        for req in self.in_flight_requests:
            if req["finish_s"] <= target_time_s:
                req["total_latency_s"] = req["finish_s"] - req["arrival_s"]
                req["ok"] = 1 if req["ttft_s"] <= self.slo_ttft_s else 0
                self.completed_requests.append(req)
            else:
                still_running.append(req)
        self.in_flight_requests = still_running

        # 5. Gather telemetry for the autoscaler
        in_flight_tokens = sum(r["prompt_tokens"] + r["actual_output_tokens"] for r in self.in_flight_requests)
        waiting_tokens = sum(r["prompt_tokens"] + r["actual_output_tokens"] for r in self.waiting_queue)
        total_cluster_capacity = self.ready_replicas * (self.blocks_per_gpu * 16)
        gpu_duty_cycle = min((in_flight_tokens / max(total_cluster_capacity, 1)) * 100.0, 100.0)

        telemetry = {
            "waiting_requests": len(self.waiting_queue),
            "in_flight_requests": len(self.in_flight_requests),
            "in_flight_tokens": in_flight_tokens,
            "waiting_tokens": waiting_tokens,
            "cpu_percent": min(gpu_duty_cycle * 0.45 + 15.0, 100.0), # host CPU proxy
            "current_rps": len(self.in_flight_requests) / step_s,
        }

        # 6. Query Autoscaler for scaling decision
        desired_replicas = self.autoscaler.evaluate(self.ready_replicas + len(self.provisioning_queue), telemetry, target_time_s)
        total_planned = self.ready_replicas + len(self.provisioning_queue)

        if desired_replicas > total_planned:
            # Trigger cloud cold-start scale-out
            diff = desired_replicas - total_planned
            for _ in range(diff):
                self.provisioning_queue.append(target_time_s + self.t_cold_s)
        elif desired_replicas < self.ready_replicas and not self.provisioning_queue:
            # Scale down newest
            self.ready_replicas = max(desired_replicas, 1)

        self.current_time_s = target_time_s
        self.timeseries.append({
            "time_s": round(self.current_time_s, 1),
            "ready_replicas": self.ready_replicas,
            "provisioning_nodes": len(self.provisioning_queue),
            "waiting_queue": len(self.waiting_queue),
            "in_flight": len(self.in_flight_requests),
            "vram_saturation": round(in_flight_tokens / max(total_cluster_capacity, 1), 3)
        })

    def run_trace(self, trace_requests: List[Dict], step_s: float = 1.0) -> Dict:
        stream = [dict(r) for r in trace_requests]
        total_duration_s = (stream[-1]["timestamp_offset_ms"] / 1000.0) + 120.0

        while self.current_time_s < total_duration_s:
            self.advance_time(step_s, stream)

        total_reqs = len(self.completed_requests)
        slo_violations = sum(1 for r in self.completed_requests if r["ttft_s"] > self.slo_ttft_s)
        avg_ttft = sum(r["ttft_s"] for r in self.completed_requests) / max(total_reqs, 1)
        
        ttfts = sorted(r["ttft_s"] for r in self.completed_requests)
        p95_ttft = ttfts[int(0.95 * total_reqs)] if ttfts else 0.0
        p99_ttft = ttfts[int(0.99 * total_reqs)] if ttfts else 0.0

        total_gpu_seconds = sum(t["ready_replicas"] * step_s for t in self.timeseries)

        return {
            "total_requests": total_reqs,
            "slo_violations": slo_violations,
            "slo_violation_rate_pct": round((slo_violations / max(total_reqs, 1)) * 100.0, 2),
            "avg_ttft_ms": round(avg_ttft * 1000, 2),
            "p95_ttft_ms": round(p95_ttft * 1000, 2),
            "p99_ttft_ms": round(p99_ttft * 1000, 2),
            "total_gpu_hours": round(total_gpu_seconds / 3600.0, 3)
        }

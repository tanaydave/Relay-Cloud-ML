#!/usr/bin/env python3
"""Recompute every number in the final report from the raw run folders (standard library only).

Reads every results/hpc/**/meta.json run folder (meta.json, requests.csv, timeseries.csv, events.json) and writes
one row per run with the metrics defined in the report (Section "Metrics and their denominators"):

  completion      100 * successful requests / all N requests
  slo2/10/30      100 * successful requests with TTFT <= 2, 10, 30 s / all N requests
  p50/p95 ttft    over successful requests only (linear interpolation, like pandas)
  p50/p95 latency over successful requests only
  ready_gpu_h     integral of ready replicas over the run (timeseries.csv)
  alloc_gpu_h     baseline replica for the whole run + every added replica from JOB_START_RUNNING until it was
                  removed (or the run ended): includes model loading, which is what a cloud provider bills
  ok_per_gpu_h    successful requests per ready GPU-hour
  peak_q          largest sample of summed vllm:num_requests_waiting; peak_router_q: C2 router queue
  adds / removes  SCALE_UP_SUBMIT (not replacements) / SCALE_DOWN_CANCEL; held: held jobs released or replaced

It also prints the cold-start breakdown over every scale-up that became healthy.

Usage (repo root):
  python3 analysis/report_metrics.py                       # table on screen, CSV in results/hpc/report_metrics.csv
  python3 analysis/report_metrics.py --filter hour_sdw450  # only runs whose folder contains the text
"""
from __future__ import annotations

import argparse
import collections
import csv
import glob
import json
import statistics
from datetime import datetime
from pathlib import Path

STOP_EVENTS = ("SCALE_DOWN_CANCEL", "JOB_GONE", "JOB_HELD_REPLACED")


def quantile(values: list[float], p: float) -> float:
    """Linear interpolation between closest ranks (pandas default)."""
    if not values:
        return float("nan")
    v = sorted(values)
    k = (len(v) - 1) * p
    f = int(k)
    c = min(f + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)


def load_events(run: Path) -> list[dict]:
    ev = json.loads((run / "events.json").read_text())
    return ev["events"] if isinstance(ev, dict) else ev


def job_times(events: list[dict]) -> tuple[dict, dict, dict, dict]:
    """First submit, running, healthy and stop time of every replica job."""
    sub: dict = {}
    run: dict = {}
    healthy: dict = {}
    stop: dict = {}
    for e in events:
        if "event" not in e:
            continue
        j, t, k = e.get("job_id"), e.get("timestamp"), e["event"]
        if k == "SCALE_UP_SUBMIT":
            sub[j] = t
        elif k == "JOB_START_RUNNING":
            run.setdefault(j, t)
        elif k == "JOB_FIRST_HEALTHY":
            healthy.setdefault(j, t)
        elif k in STOP_EVENTS:
            stop.setdefault(j, t)
    return sub, run, healthy, stop


def run_metrics(run: Path) -> dict:
    meta = json.loads((run / "meta.json").read_text())
    settings = meta.get("settings", {})
    with open(run / "requests.csv", newline="") as f:
        reqs = list(csv.DictReader(f))
    with open(run / "timeseries.csv", newline="") as f:
        ts = list(csv.DictReader(f))
    events = load_events(run)

    n = len(reqs)
    ok = [r for r in reqs if r["ok"] == "1"]
    ttft = [float(r["ttft_s"]) for r in ok]
    lat = [float(r["latency_s"]) for r in ok]
    t = [float(r["time"]) for r in ts]
    ready = [float(r["replicas_ready"]) for r in ts]
    ready_h = sum((t[i + 1] - t[i]) * ready[i] for i in range(len(t) - 1)) / 3600

    _, running, _, stop = job_times(events)
    t_end = t[-1]
    added = sum(min(stop.get(j, t_end), t_end) - running[j] for j in running if running[j] <= t_end) / 3600
    alloc_h = (t_end - t[0]) / 3600 + added

    kinds = collections.Counter(e.get("event") for e in events)
    adds = sum(e.get("event") == "SCALE_UP_SUBMIT" and not e.get("detail") for e in events)
    waiting = [float(r["waiting"]) for r in ts]
    router_q = [float(r.get("router_queued") or 0) for r in ts]

    return {
        "run": str(run).split("results/hpc/", 1)[-1],
        "N": n,
        "ok": len(ok),
        "completion": 100 * len(ok) / n,
        "slo2": 100 * sum(x <= 2 for x in ttft) / n,
        "slo10": 100 * sum(x <= 10 for x in ttft) / n,
        "slo30": 100 * sum(x <= 30 for x in ttft) / n,
        "p50_ttft": quantile(ttft, 0.5),
        "p95_ttft": quantile(ttft, 0.95),
        "p50_latency": quantile(lat, 0.5),
        "p95_latency": quantile(lat, 0.95),
        "ready_gpu_h": ready_h,
        "alloc_gpu_h": alloc_h,
        "loading_share": 100 * (1 - ready_h / alloc_h) if alloc_h else float("nan"),
        "ok_per_gpu_h": len(ok) / ready_h if ready_h else float("nan"),
        "peak_ready": int(max(ready)),
        "mean_ready": sum(ready) / len(ready),
        "peak_q": int(max(waiting)),
        "peak_router_q": int(max(router_q)),
        "adds": adds,
        "removes": kinds.get("SCALE_DOWN_CANCEL", 0),
        "held": kinds.get("JOB_HELD_REPLACED", 0) + kinds.get("JOB_HELD_RELEASED", 0),
        "max_replicas": settings.get("MAX_REPLICAS", ""),
        "t_cold": settings.get("COLD_START_S", ""),
        "scale_down_window": settings.get("SCALE_DOWN_WINDOW_S", ""),
        "cancel": settings.get("ROUTER_CANCEL_ON_DISCONNECT", ""),
        "slurm_job": settings.get("SLURM_JOB_ID", ""),
        "commit": (meta.get("git_commit") or "")[:7],
    }


def cold_starts(runs: list[Path]) -> dict[str, list[float]]:
    """Seconds per phase for every scale-up that reached its first healthy check."""
    phases: dict[str, list[float]] = {"submit_to_running": [], "running_to_healthy": [], "total": []}
    for run in runs:
        sub, running, healthy, _ = job_times(load_events(run))
        for j in healthy:
            if j in sub and j in running:
                phases["submit_to_running"].append(running[j] - sub[j])
                phases["running_to_healthy"].append(healthy[j] - running[j])
                phases["total"].append(healthy[j] - sub[j])
    return phases


def fmt(v: object) -> str:
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--results", default="results/hpc", help="folder with the run folders")
    p.add_argument("--filter", default="", help="only runs whose path contains this text")
    p.add_argument("--out", default="results/hpc/report_metrics.csv", help="CSV output ('' for none)")
    args = p.parse_args()

    runs = [Path(m).parent for m in sorted(glob.glob(f"{args.results}/**/meta.json", recursive=True))]
    runs = [r for r in runs if args.filter in str(r) and (r / "events.json").exists()]
    if not runs:
        raise SystemExit(f"no run folders with meta.json under {args.results}")
    rows = [run_metrics(r) for r in runs]

    if args.out:
        with open(args.out, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    shown = ["run", "N", "completion", "slo2", "slo30", "p50_ttft", "p95_ttft", "ready_gpu_h", "alloc_gpu_h",
             "peak_ready", "peak_q", "adds", "removes", "held"]
    print(" | ".join(shown))
    for r in rows:
        print(" | ".join(fmt(r[c]) for c in shown))

    print("\nCold start (seconds, every scale-up that became healthy):")
    for name, v in cold_starts(runs).items():
        if v:
            v = sorted(v)
            print(f"  {name:20s} n={len(v)} min {v[0]:.0f}  median {statistics.median(v):.0f}  "
                  f"p90 {v[int(0.9 * (len(v) - 1))]:.0f}  max {v[-1]:.0f}")
    if args.out:
        print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()

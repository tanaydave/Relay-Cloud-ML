import argparse
import csv
import glob
import json
import math
import os
import re
import subprocess
import sys
import time
from typing import Dict, List, Optional
import requests

timeseries_records: List[Dict[str, float]] = []
events_records: List[Dict] = []
managed_jobs: Dict[str, Dict] = {}  # job_id -> {submit_time, start_time, registry_time, healthy_time}
past_jobs: Dict[str, Dict] = {}     # jobs cancelled or gone from squeue, kept for events.json
held_counts: Dict[str, int] = {}    # times each replica job was found held by Slurm
last_scale_down_time = 0.0


def log_event(event_type: str, job_id: str, detail: str = ""):
    rec = {
        "timestamp": time.time(),
        "event": event_type,
        "job_id": job_id,
        "detail": detail
    }
    events_records.append(rec)
    print(f"[Autoscaler Event] {event_type} - Job: {job_id} {detail}")


def submit_replica(detail: str = "") -> Optional[str]:
    cmd = ["sbatch", "--export=ALL", "hpc/vllm_replica.sbatch"]
    if os.environ.get("RELAY_REPLICA_JOB_NAME"):  # set by control.sbatch, so cleanup cancels only this run's replicas
        cmd[1:1] = [f"--job-name={os.environ['RELAY_REPLICA_JOB_NAME']}"]
    if os.environ.get("RELAY_REPLICA_TIME"):  # set by control.sbatch for 2 hour runs only
        cmd[1:1] = [f"--time={os.environ['RELAY_REPLICA_TIME']}"]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        # Parse: Submitted batch job 123456
        match = re.search(r"Submitted batch job (\d+)", res.stdout)
        if match:
            job_id = match.group(1)
            t_now = time.time()
            managed_jobs[job_id] = {
                "submit_time": t_now,
                "start_time": None,
                "registry_time": None,
                "healthy_time": None
            }
            log_event("SCALE_UP_SUBMIT", job_id, detail)
            return job_id
    except Exception as e:
        print(f"[Autoscaler] Failed to submit replica: {e}")
    return None


def cancel_replica(job_id: str):
    cmd = ["scancel", job_id]
    try:
        subprocess.run(cmd, check=True)
        log_event("SCALE_DOWN_CANCEL", job_id)
        if job_id in managed_jobs:
            past_jobs[job_id] = {**managed_jobs.pop(job_id), "end_time": time.time()}
    except Exception as e:
        print(f"[Autoscaler] Failed to cancel job {job_id}: {e}")


def unhold_replica(job_id: str, reason: str):
    # Burst can fail to start a job on a GPU node that is still booting and then hold it
    # ("user env retrieval failed requeued held"); a held job never starts and would block scale ups.
    # First time: release it. If release is refused or it is held again: cancel it and submit a new one.
    held_counts[job_id] = held_counts.get(job_id, 0) + 1
    if held_counts[job_id] == 1:
        res = subprocess.run(["scontrol", "release", job_id], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0:
            log_event("JOB_HELD_RELEASED", job_id, reason)
            return
    log_event("JOB_HELD_REPLACED", job_id, reason)
    subprocess.run(["scancel", job_id], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if job_id in managed_jobs:
        past_jobs[job_id] = {**managed_jobs.pop(job_id), "end_time": time.time()}
    submit_replica(detail=f"replaces held job {job_id}")


def update_job_states(registry_dir: str):
    # Check squeue for start_time, and forget jobs that have left the queue (failed, timed out, cancelled),
    # so a dead job no longer counts toward MAX_REPLICAS and blocks scale ups.
    try:
        user = os.environ.get("USER", os.environ.get("NETID", ""))
        res = subprocess.run(["squeue", "-h", "-u", user, "-o", "%i %T %r"], stdout=subprocess.PIPE, text=True)
        queued: Dict[str, str] = {}
        reasons: Dict[str, str] = {}
        for line in res.stdout.strip().splitlines():
            parts = line.split(maxsplit=2)
            if len(parts) >= 2:
                queued[parts[0]] = parts[1]
                reasons[parts[0]] = parts[2] if len(parts) == 3 else ""
        for jid, state in list(queued.items()):
            if state == "PENDING" and jid in managed_jobs and "held" in reasons[jid].lower():
                unhold_replica(jid, reasons[jid])
                continue
            if state == "RUNNING" and jid in managed_jobs and managed_jobs[jid]["start_time"] is None:
                managed_jobs[jid]["start_time"] = time.time()
                log_event("JOB_START_RUNNING", jid)
        if res.returncode == 0:
            now = time.time()
            for jid in list(managed_jobs):
                if jid not in queued and now - managed_jobs[jid]["submit_time"] > 60:
                    past_jobs[jid] = {**managed_jobs.pop(jid), "end_time": now}
                    log_event("JOB_GONE", jid, "no longer in squeue")
    except Exception:
        pass

    # Check registry files
    if os.path.isdir(registry_dir):
        for f in glob.glob(os.path.join(registry_dir, "*")):
            jid = os.path.basename(f)
            if jid in managed_jobs and managed_jobs[jid]["registry_time"] is None:
                managed_jobs[jid]["registry_time"] = time.time()
                log_event("JOB_REGISTERED", jid)


def scrape_metrics(healthy_endpoints: List[str]) -> Dict[str, float]:
    total_waiting = 0.0
    total_running = 0.0
    total_cpu_seconds = 0.0
    total_kv_cache_perc = 0.0

    for ep in healthy_endpoints:
        url = f"http://{ep}/metrics"
        try:
            r = requests.get(url, timeout=2.0)
            if r.status_code == 200:
                # vLLM renamed vllm:gpu_cache_usage_perc to vllm:kv_cache_usage_perc; some versions publish both.
                # Use the new name when present so one replica is never counted twice.
                kv_name = "kv_cache_usage_perc" if "kv_cache_usage_perc" in r.text else "gpu_cache_usage_perc"
                for line in r.text.splitlines():
                    if "num_requests_waiting" in line and not line.startswith("#"):
                        val = float(line.split()[-1])
                        total_waiting += val
                    elif "num_requests_running" in line and not line.startswith("#"):
                        val = float(line.split()[-1])
                        total_running += val
                    elif kv_name in line and not line.startswith("#"):
                        val = float(line.split()[-1])
                        total_kv_cache_perc += val
                    elif "process_cpu_seconds_total" in line and not line.startswith("#"):
                        val = float(line.split()[-1])
                        total_cpu_seconds += val
        except Exception as e:
            print(f"[Autoscaler] Scrape error for {ep}: {e}")

    return {
        "waiting": total_waiting,
        "running": total_running,
        "cpu_seconds": total_cpu_seconds,
        "kv_cache_perc": total_kv_cache_perc,
    }


def router_queued(router_url: str) -> float:
    """Requests waiting in the router's own queue (the C2 router); 0 for the round robin router."""
    if not router_url:
        return 0.0
    try:
        r = requests.get(f"{router_url}/router/status", timeout=2.0)
        return float(r.json().get("queued", 0) or 0)
    except Exception:
        return 0.0


def main():
    global last_scale_down_time
    parser = argparse.ArgumentParser(description="Relay HPC Autoscaler")
    parser.add_argument("--strategy", choices=["a", "b", "c", "none"], default="b", help="Autoscaling strategy (a=CPU, b=Queue, c=TAP-Scale)")
    parser.add_argument("--threshold", type=float, default=None, help="Threshold value (queue or cpu %)")
    parser.add_argument("--results-dir", type=str, default=".", help="Directory to save output timeseries.csv")
    parser.add_argument("--cold-start-s", type=float, default=float(os.environ.get("COLD_START_S", 180.0)),
                        help="Strategy C prediction horizon in seconds (default: COLD_START_S, else 180)")
    args = parser.parse_args()

    netid = os.environ.get("NETID", os.environ.get("USER", ""))
    registry_dir = os.environ.get("REGISTRY") or (os.environ.get("RELAY_SCRATCH", f"/scratch/{netid}/relay") + "/registry")
    router_url = os.environ.get("ROUTER_URL", "")

    check_interval = int(os.environ.get("CHECK_INTERVAL_S", 15))
    scale_down_window = int(os.environ.get("SCALE_DOWN_WINDOW_S", 120))
    min_replicas = int(os.environ.get("MIN_REPLICAS", 1))
    max_replicas = int(os.environ.get("MAX_REPLICAS", 3))

    cpu_target = args.threshold or float(os.environ.get("CPU_TARGET_PERCENT", 60.0))
    queue_threshold = args.threshold or float(os.environ.get("QUEUE_THRESHOLD", 5.0))
    tap_threshold = args.threshold or float(os.environ.get("TAP_SATURATION_THRESHOLD", 0.80))
    t_cold_s = args.cold_start_s
    ewma_alpha = float(os.environ.get("TAP_EWMA_ALPHA", 0.35))

    print(f"[Autoscaler] Strategy: {args.strategy.upper()} | Min: {min_replicas} | Max: {max_replicas} | Interval: {check_interval}s"
          f" | Scale down window: {scale_down_window}s | CPU target: {cpu_target}% | Queue threshold: {queue_threshold}"
          f" | C threshold: {tap_threshold} | C horizon: {t_cold_s}s | C EWMA alpha: {ewma_alpha}")

    last_cpu_seconds = 0.0
    last_scrape_time = time.time()
    prev_omega = 0.0
    velocity_ewma = 0.0

    # Discover existing replicas registered at start
    if os.path.isdir(registry_dir):
        for f in glob.glob(os.path.join(registry_dir, "*")):
            jid = os.path.basename(f)
            managed_jobs[jid] = {
                "submit_time": time.time(),
                "start_time": time.time(),
                "registry_time": time.time(),
                "healthy_time": time.time()
            }

    def save_results(signum=None, frame=None):
        os.makedirs(args.results_dir, exist_ok=True)
        ts_path = os.path.join(args.results_dir, "timeseries.csv")
        with open(ts_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["time", "replicas_ready", "waiting", "running", "cpu", "gpu_nodes",
                                                   "p95_ttft", "kv_cache", "router_queued"])
            writer.writeheader()
            writer.writerows(timeseries_records)
        print(f"[Autoscaler] Saved {len(timeseries_records)} records to {ts_path}")

        events_path = os.path.join(args.results_dir, "events.json")
        with open(events_path, "w") as f:
            json.dump({"events": events_records, "jobs": {**past_jobs, **managed_jobs}}, f, indent=2)
        print(f"[Autoscaler] Saved timeline events to {events_path}")
        sys.exit(0)

    import signal
    signal.signal(signal.SIGINT, save_results)
    signal.signal(signal.SIGTERM, save_results)

    while True:
        t_start = time.time()
        update_job_states(registry_dir)

        # Discover healthy endpoints from router or registry
        healthy_endpoints = []
        registered_job_ids = []
        if os.path.isdir(registry_dir):
            for f in glob.glob(os.path.join(registry_dir, "*")):
                jid = os.path.basename(f)
                try:
                    with open(f, "r") as fp:
                        ep = fp.read().strip()
                        if ep:
                            # Quick health check
                            r = requests.get(f"http://{ep}/health", timeout=1.5)
                            if r.status_code == 200:
                                healthy_endpoints.append(ep)
                                registered_job_ids.append(jid)
                                if jid in managed_jobs and managed_jobs[jid]["healthy_time"] is None:
                                    managed_jobs[jid]["healthy_time"] = time.time()
                                    log_event("JOB_FIRST_HEALTHY", jid)
                except Exception:
                    pass

        num_ready = len(healthy_endpoints)
        metrics = scrape_metrics(healthy_endpoints)
        # Requests waiting in the router count as waiting too: in the original runs every waiting request sat
        # inside vLLM; the C2 router holds some itself, and B and C must still see them.
        queued_in_router = router_queued(router_url)
        metrics["waiting_vllm"] = metrics["waiting"]
        metrics["waiting"] += queued_in_router
        now = time.time()

        # Calculate CPU percent rate
        dt = max(now - last_scrape_time, 1e-3)
        cpu_delta = max(metrics["cpu_seconds"] - last_cpu_seconds, 0.0)
        cpu_percent = (cpu_delta / (dt * max(num_ready, 1))) * 100.0 if num_ready > 0 else 0.0

        last_cpu_seconds = metrics["cpu_seconds"]
        last_scrape_time = now

        timeseries_records.append({
            "time": round(now, 2),
            "replicas_ready": num_ready,
            "waiting": metrics["waiting_vllm"],
            "running": metrics["running"],
            "cpu": round(cpu_percent, 2),
            "gpu_nodes": num_ready,
            "p95_ttft": 0.0,
            "kv_cache": round(metrics["kv_cache_perc"] / num_ready, 4) if num_ready > 0 else 0.0,
            "router_queued": queued_in_router,
        })

        # Autoscaling Logic (Same math as Kubernetes HPA / KEDA)
        desired_replicas = max(num_ready, 1)

        if args.strategy == "b":
            # KEDA queue based: sum(waiting) / ready_replicas > queue_threshold
            if num_ready > 0:
                avg_waiting = metrics["waiting"] / num_ready
                if avg_waiting > queue_threshold:
                    desired_replicas = min(num_ready + 1, max_replicas)
                elif avg_waiting == 0 and num_ready > min_replicas:
                    desired_replicas = max(num_ready - 1, min_replicas)

        elif args.strategy == "a":
            # HPA CPU based: ceil(current * (cpu_percent / cpu_target))
            if num_ready > 0 and cpu_percent > 0:
                desired_replicas = math.ceil(num_ready * (cpu_percent / cpu_target))
                desired_replicas = max(min_replicas, min(desired_replicas, max_replicas))

        elif args.strategy == "c":
            # TAP-Scale: universal saturation Omega(t) = VRAM KV-cache + batch-slot backlog, projected over T_cold
            if num_ready > 0:
                vram_sat = metrics["kv_cache_perc"] / num_ready
                slot_backlog = metrics["waiting"] / (num_ready * 256.0)
                omega = vram_sat + slot_backlog
                instant_vel = (omega - prev_omega) / dt
                velocity_ewma = (ewma_alpha * instant_vel) + ((1.0 - ewma_alpha) * velocity_ewma)
                projected_omega = omega + (velocity_ewma * t_cold_s)
                prev_omega = omega

                if projected_omega > tap_threshold:
                    needed = math.ceil((projected_omega / 0.65) * num_ready)
                    desired_replicas = min(max(num_ready + 1, needed), max_replicas)
                elif omega < 0.25 and num_ready > min_replicas:
                    desired_replicas = max(num_ready - 1, min_replicas)

        # Execute scale decisions
        current_total = len(managed_jobs)
        if desired_replicas > current_total and current_total < max_replicas:
            print(f"[Autoscaler] Scaling UP: {current_total} -> {desired_replicas}")
            submit_replica()
        elif desired_replicas < num_ready and (now - last_scale_down_time) > scale_down_window:
            if registered_job_ids and len(registered_job_ids) > min_replicas:
                newest_jid = sorted(registered_job_ids)[-1]
                print(f"[Autoscaler] Scaling DOWN: removing newest replica {newest_jid}")
                cancel_replica(newest_jid)
                last_scale_down_time = now

        # Sleep remaining interval
        elapsed = time.time() - t_start
        time.sleep(max(check_interval - elapsed, 1.0))


if __name__ == "__main__":
    main()

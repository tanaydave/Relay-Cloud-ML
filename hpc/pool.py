"""Relay warm GPU pool for NYU HPC Burst: hold POOL_SIZE vLLM replicas, keep idle ones busy, then run a study.

    python3 -u hpc/pool.py serve --size 5 --study jsq     (run by hpc/pool.sbatch, not by hand)

How it works:
  * Submits single GPU replica jobs (job name relay-pool) until POOL_SIZE are queued or running. Each one
    registers host:port in $RELAY_SCRATCH/pool/<job id>. A replica that ends is replaced.
  * Every healthy pool replica that no experiment is using gets filler traffic: prompts from
    loadtest/prompts.json, 128 output tokens, FILLER_CONCURRENCY requests at a time with FILLER_PAUSE_S between
    them, so its GPU stays in use.
  * The first time all POOL_SIZE replicas are healthy it runs `CHAIN=1 bash hpc/run_study.sh <study>` with
    POOL=1, so every run takes replicas from the pool instead of submitting cold ones.
  * Experiment runs take a replica by copying its pool file into $RELAY_SCRATCH/registry (the router's list)
    and give it back by deleting that copy. Filler traffic stops while a replica is in the registry.
  * When the study's control jobs (relay-ctrl) are all gone it cancels the pool replicas and exits.
Pool timings (submit, running, healthy, taken, returned) go to results/hpc/pool/pool_<job id>.json.

take_replica() and release_replica() are used by hpc/autoscaler.py and hpc/control.sbatch (`pool.py take`).
"""
import argparse
import asyncio
import glob
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from typing import Dict, List, Optional


def relay_scratch() -> str:
    netid = os.environ.get("NETID", os.environ.get("USER", ""))
    return os.environ.get("RELAY_SCRATCH", f"/scratch/{netid}/relay")


def pool_dir() -> str:
    return os.path.join(relay_scratch(), "pool")


def registry_dir() -> str:
    return os.path.join(relay_scratch(), "registry")


def read_entries(directory: str) -> Dict[str, str]:
    """job id -> host:port for every file in directory."""
    out: Dict[str, str] = {}
    for f in glob.glob(os.path.join(directory, "*")):
        try:
            with open(f) as fp:
                ep = fp.read().strip()
            if ep:
                out[os.path.basename(f)] = ep
        except OSError:
            pass
    return out


def is_healthy(endpoint: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"http://{endpoint}/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def take_replica(registry: Optional[str] = None) -> Optional[str]:
    """Move one healthy, unused pool replica into the registry. Returns its job id, or None if none is free."""
    registry = registry or registry_dir()
    os.makedirs(registry, exist_ok=True)
    used = set(read_entries(registry))
    for jid, ep in sorted(read_entries(pool_dir()).items()):
        if jid not in used and is_healthy(ep):
            shutil.copyfile(os.path.join(pool_dir(), jid), os.path.join(registry, jid))
            return jid
    return None


def release_replica(jid: str, registry: Optional[str] = None) -> None:
    """Give a replica back to the pool: the router stops using it and filler traffic resumes."""
    try:
        os.remove(os.path.join(registry or registry_dir(), jid))
    except FileNotFoundError:
        pass


def drop_dead_entries(registry: Optional[str] = None) -> List[str]:
    """Remove registry entries whose pool replica has ended. Returns the job ids removed."""
    registry = registry or registry_dir()
    alive = set(read_entries(pool_dir()))
    gone = [jid for jid in read_entries(registry) if jid not in alive]
    for jid in gone:
        release_replica(jid, registry)
    return gone


# ---------------------------------------------------------------- serve (runs inside hpc/pool.sbatch)

def squeue_ids(name: str) -> List[str]:
    user = os.environ.get("USER", "")
    res = subprocess.run(["squeue", "-h", "-u", user, "-n", name, "-o", "%i %T"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return [line.split()[0] for line in res.stdout.splitlines() if line.strip()]


def squeue_states(name: str) -> Dict[str, str]:
    user = os.environ.get("USER", "")
    res = subprocess.run(["squeue", "-h", "-u", user, "-n", name, "-o", "%i %T"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    out = {}
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2:
            out[parts[0]] = parts[1]
    return out


def submit_pool_replica(time_limit: str) -> Optional[str]:
    env = dict(os.environ, REPLICA_REGISTRY=pool_dir())
    cmd = ["sbatch", "--parsable", "--export=ALL", "-J", "relay-pool", f"--time={time_limit}",
           "hpc/vllm_replica.sbatch"]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    m = re.match(r"(\d+)", res.stdout.strip())
    if not m:
        print(f"[Pool] sbatch failed: {res.stderr.strip()}", flush=True)
        return None
    return m.group(1)


async def filler_worker(session, jid: str, endpoint: str, prompts: List[str], model_id: str,
                        pause_s: float, state: Dict) -> None:
    """Send filler requests to one idle pool replica until it is taken, ends, or the pool stops."""
    url = f"http://{endpoint}/v1/chat/completions"
    while not state["stop"] and jid in state["idle"]:
        body = {"model": model_id, "max_tokens": 128, "temperature": 0, "ignore_eos": True,
                "messages": [{"role": "user", "content": random.choice(prompts)}]}
        try:
            async with session.post(url, json=body) as r:
                await r.read()
                state["filler_ok" if r.status == 200 else "filler_err"] += 1
        except Exception:
            state["filler_err"] += 1
            await asyncio.sleep(2.0)
        await asyncio.sleep(pause_s)


async def serve(args: argparse.Namespace) -> None:
    import aiohttp  # only the pool job needs it; take/release stay standard library

    os.makedirs(pool_dir(), exist_ok=True)
    os.makedirs(registry_dir(), exist_ok=True)
    for f in glob.glob(os.path.join(pool_dir(), "*")):   # files left by an earlier pool
        os.remove(f)
    with open(args.prompts) as fp:
        prompts = [p if isinstance(p, str) else json.dumps(p) for p in json.load(fp)]
    model_id = os.environ.get("MODEL_ID", "Qwen/Qwen2.5-7B-Instruct")
    log_path = os.path.join(args.log_dir, f"pool_{os.environ.get('SLURM_JOB_ID', 'local')}.json")
    os.makedirs(args.log_dir, exist_ok=True)

    jobs: Dict[str, Dict] = {}          # job id -> timings
    events: List[Dict] = []
    state = {"stop": False, "idle": set(), "filler_ok": 0, "filler_err": 0}
    tasks: Dict[str, asyncio.Future] = {}
    study_started = 0.0   # time the study was submitted, 0 = not yet
    ctrl_seen = False
    last_print = 0.0

    def event(kind: str, jid: str) -> None:
        events.append({"timestamp": time.time(), "event": kind, "job_id": jid})
        print(f"[Pool] {kind} {jid}", flush=True)

    def save() -> None:
        with open(log_path, "w") as fp:
            json.dump({"pool_size": args.size, "study": args.study, "jobs": jobs, "events": events,
                       "filler_ok": state["filler_ok"], "filler_err": state["filler_err"]}, fp, indent=2)

    conc = int(os.environ.get("FILLER_CONCURRENCY", args.concurrency))
    pause = float(os.environ.get("FILLER_PAUSE_S", args.pause))
    timeout = aiohttp.ClientTimeout(total=300)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            now = time.time()
            states = squeue_states("relay-pool")
            # keep POOL_SIZE replica jobs queued or running
            for jid, st in states.items():
                if jid in jobs and st == "RUNNING" and jobs[jid]["running"] is None:
                    jobs[jid]["running"] = now
                    event("RUNNING", jid)
            if len(states) < args.size:
                jid = submit_pool_replica(args.replica_time)
                if jid:
                    jobs[jid] = {"submit": now, "running": None, "healthy": None}
                    event("SUBMIT", jid)

            pool = read_entries(pool_dir())
            active = set(read_entries(registry_dir()))
            healthy = {jid: ep for jid, ep in pool.items() if is_healthy(ep)}
            for jid in healthy:
                if jid in jobs and jobs[jid]["healthy"] is None:
                    jobs[jid]["healthy"] = now
                    event("HEALTHY", jid)
            idle = {jid for jid in healthy if jid not in active}
            for jid in idle - state["idle"]:
                event("FILLER_ON", jid)
            for jid in state["idle"] - idle:
                event("FILLER_OFF", jid)
            state["idle"] = idle
            for jid in idle:
                if jid not in tasks or tasks[jid].done():
                    tasks[jid] = asyncio.gather(*[
                        filler_worker(session, jid, healthy[jid], prompts, model_id, pause, state)
                        for _ in range(conc)])

            if not study_started and len(healthy) >= args.size and args.study:
                print(f"[Pool] All {args.size} replicas healthy. Starting study {args.study}.", flush=True)
                env = dict(os.environ, CHAIN="1", POOL="1")
                subprocess.run(["bash", "hpc/run_study.sh", args.study], env=env, check=False)
                study_started = now
                event("STUDY_SUBMITTED", args.study)
            elif study_started:
                if squeue_ids("relay-ctrl"):
                    ctrl_seen = True
                elif ctrl_seen:
                    print("[Pool] Study finished. Releasing the pool.", flush=True)
                    break
                elif now - study_started > 120:
                    print("[Pool] No relay-ctrl job appeared after the study was submitted. Releasing the pool.",
                          flush=True)
                    break

            if now - last_print > 60:
                print(f"[Pool] queued/running {len(states)}/{args.size}, healthy {len(healthy)}, "
                      f"in experiment {len(active & set(healthy))}, filler ok {state['filler_ok']} "
                      f"err {state['filler_err']}", flush=True)
                save()
                last_print = now
            await asyncio.sleep(5)

        state["stop"] = True
        for t in tasks.values():
            t.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)

    subprocess.run(["scancel", "-u", os.environ.get("USER", ""), "-n", "relay-pool"], check=False)
    save()


def main() -> None:
    parser = argparse.ArgumentParser(description="Relay warm GPU pool (see module docstring)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="hold the pool, keep idle replicas busy, run the study")
    s.add_argument("--size", type=int, default=int(os.environ.get("POOL_SIZE", 5)))
    s.add_argument("--study", default="", help="study for hpc/run_study.sh once the pool is full")
    s.add_argument("--replica-time", default=os.environ.get("POOL_REPLICA_TIME", "24:00:00"))
    s.add_argument("--concurrency", type=int, default=1, help="filler requests in flight per idle replica")
    s.add_argument("--pause", type=float, default=1.0, help="seconds between filler requests per worker")
    s.add_argument("--prompts", default="loadtest/prompts.json")
    s.add_argument("--log-dir", default="results/hpc/pool")
    sub.add_parser("take", help="move one free pool replica into the registry; prints its job id")
    args = parser.parse_args()

    if args.cmd == "take":
        jid = take_replica()
        if not jid:
            sys.exit(1)
        print(jid)
    else:
        asyncio.run(serve(args))


if __name__ == "__main__":
    main()

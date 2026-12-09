# Running Relay on NYU HPC Burst (OOD / Slurm)

Complete step-by-step guide for running Relay on **NYU HPC Burst (Open OnDemand)** using the course allocation (`csci_ga_3033_085-2026fa`).

---

## 1. Architecture on HPC

```text
                       [ control.sbatch (CPU Node: n2c48m24) ]
                                      │
              ┌───────────────────────┼───────────────────────┐
              ▼                       ▼                       ▼
      [ hpc/router.py ]      [ hpc/autoscaler.py ]    [ Locust Loadgen ]
     (Port: 15000-25000)      (Checks every 15s)    (Steady/Ramp/Spike)
              │                       │                       │
              │              ┌────────┴────────┐              │
              │              ▼                 ▼              │
              │        Scale UP:         Scale DOWN:          │
              │        sbatch GPU       scancel <jid>         │
              │              │                                │
              └──────────────┼────────────────────────────────┘
                             ▼
                 [ 1 to 3 vLLM Replicas ]
                 (A100 GPU: c12m85-a100-1)
                 (Registered in /scratch/$USER/relay/registry)
```

| GCP / K8s Piece | HPC Burst Replacement |
| :--- | :--- |
| vLLM pod | One Slurm GPU job per replica (`hpc/vllm_replica.sbatch`) |
| Kubernetes Service | `hpc/router.py` (async round-robin proxy with `/health` checks) |
| HPA & KEDA | `hpc/autoscaler.py` (implements Strategy A CPU & Strategy B queue rules via `sbatch`/`scancel`) |
| Prometheus | `hpc/autoscaler.py` scrapes `/metrics` every 15s and writes `timeseries.csv` |
| GPU node start | Slurm `CF` provisioning + model load (recorded in `events.json`) |

---

## 2. Cluster & Storage Rules

- **Slurm Account:** `csci_ga_3033_085-2026fa` (check with `my_slurm_accounts`; 300 GPU hours total).
- **GPU Partition (Replicas):** `c12m85-a100-1` (`--gres=gpu:a100:1`) — fastest and matches `hpc/vllm_replica.sbatch`.
- **CPU Partition (Control / Locust / OOD):** `n2c48m24` (`--cpus-per-task=4 --mem=16GB`).
- **Storage:** Keep code in `$HOME` (`~/Relay-Cloud-ML-main`). Keep the Singularity `.sif` image, model weights, and Python `venv` in `/scratch/$USER` so `$HOME` quota never fills up.

---

## 3. One-Time Setup (CPU Terminal)

Open an Open OnDemand terminal (**Clusters -> >_Burst Shell Access** or a CPU Jupyter terminal with 4 cores, 16 GB RAM, 0 GPUs):

```bash
# 1. Enter the repo and sync main
cd ~/Relay-Cloud-ML-main
git pull origin main

# 2. Configure relay.env (never commit this file)
if [ ! -f config/relay.env ]; then
  cp config/relay.env.example config/relay.env
  sed -i "s/REPLACE_WITH_YOUR_NETID/$USER/g" config/relay.env
  sed -i 's/REPLACE_WITH_PINNED_VERSION/v0.6.3.post1/g' config/relay.env
  sed -i 's/SLURM_ACCOUNT="REPLACE"/SLURM_ACCOUNT="csci_ga_3033_085-2026fa"/g' config/relay.env
fi
chmod +x hpc/*.sh

# 3. Create a Python venv in /scratch and install dependencies
python3 -m venv /scratch/$USER/relay_env
source /scratch/$USER/relay_env/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

# 4. Pull the vLLM Singularity image and Qwen2.5-1.5B-Instruct weights to /scratch
bash hpc/download_model.sh
```

Verify the downloads in `/scratch`:
```bash
ls -lh /scratch/$USER/relay/vllm-openai_v0.6.3.post1.sif
ls -lh /scratch/$USER/models/Qwen2.5-1.5B-Instruct/
```

---

## 4. Smoke Test (1 GPU Replica)

Verify a single A100 replica boots via Singularity and answers requests:

```bash
rm -f /scratch/$USER/relay/registry/*
sbatch hpc/vllm_replica.sbatch
squeue -u $USER
tail -f logs/vllm-*.out
```

> **Slurm States:** `PD` = Pending in queue, `CF` = Google Cloud node powering on (~2–4 min; do not cancel), `R` = Running.

Once `logs/vllm-*.out` shows `Application startup complete.`, press `Ctrl + C` and test:

```bash
export REPLICA_ENDPOINT=$(cat /scratch/$USER/relay/registry/* | head -n 1)
curl "http://${REPLICA_ENDPOINT}/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{"model":"Qwen/Qwen2.5-1.5B-Instruct","messages":[{"role":"user","content":"Hello"}],"max_tokens":32}'
curl -s "http://${REPLICA_ENDPOINT}/metrics" | grep num_requests_waiting

# Clean up test replica
scancel -u $USER -n relay-vllm
scancel -u $USER -n relay-poolmgr,relay-pool
rm -f /scratch/$USER/relay/registry/*
```

---

## 5. Running Experiments

Make sure your venv is active (`source /scratch/$USER/relay_env/bin/activate`) and pass `--export=ALL` if Slurm env retrieval fails.

### Single Run
```bash
# Syntax: sbatch --export=ALL hpc/control.sbatch <study> <strategy: a|b|c> <pattern: sharegpt|azure_conv|azure_code|steady|ramp|spike> <repeat> [threshold]
sbatch --export=ALL hpc/control.sbatch sharegpt b sharegpt 1
sbatch --export=ALL hpc/control.sbatch azure c azure_conv 1
```
Monitor live:
```bash
squeue -u $USER
tail -f $(ls -t logs/control-*.out | head -n 1)
tail -f $(ls -t logs/autoscaler-*.log | head -n 1)
```

### Quick A/B Comparison (1 Repeat Each, ~26 min)
```bash
bash hpc/run_ab_once.sh
```

### Full Studies
```bash
# 3-strategy comparison on ShareGPT v3 (a, b, c)
nohup bash hpc/run_study.sh sharegpt > logs/study_sharegpt.log 2>&1 &

# 3-strategy comparison on real Azure LLM Inference Traces (conv & code × a, b, c)
nohup bash hpc/run_study.sh azure > logs/study_azure.log 2>&1 &

# Main study: 18 runs (strategies a & b × steady, ramp, spike × 3 repeats)
nohup bash hpc/run_study.sh main > logs/study_main.log 2>&1 &

# 3-strategy comparison across synthetic shapes (steady, ramp, spike × a, b, c)
nohup bash hpc/run_study.sh main3 > logs/study_main3.log 2>&1 &

# Threshold sweep: strategy b × spike × thresholds 2, 5, 10 × 2 repeats
bash hpc/run_study.sh sweep
```

Results are saved under `results/hpc/<study>/<strategy>_<pattern>_r<repeat>/` with `meta.json`, `requests.csv`, `timeseries.csv`, and `events.json`.

### Queue-Aware Routing (JSQ)
`hpc/router.py` has two modes. `rr` (default) sends requests to replicas in turn. `jsq` (join the shortest queue) sends each request to the replica with the fewest requests in flight from the router (running plus waiting), counted in the router so it is exact at every request. A replica that has just started has none in flight, so it takes new requests at once instead of only every third one.

```bash
# Strategy C, round robin vs JSQ, on ShareGPT and both Azure traces: 6 runs, about 2 hours.
# CHAIN=1 submits all runs at once; Slurm starts each after the previous ends (--dependency=singleton),
# so no idle runner process is needed (Burst cancels jobs with low CPU use) and you can log off.
CHAIN=1 bash hpc/run_study.sh jsq
squeue -u $USER        # one relay-ctrl running, the rest pending with reason (Dependency)

# One JSQ run (any study, strategy and pattern): set ROUTING in the environment
ROUTING=jsq sbatch --export=ALL hpc/control.sbatch jsq c azure_conv 1

# While it runs, see the mode and the requests in flight per replica (port is in the control log)
grep 'Starting router on port' $(ls -t logs/control-*.out | head -n 1)
```
JSQ runs get `_jsq` at the end of their folder name, for example `results/hpc/jsq/c_azure_conv_r1_jsq/`, and `meta.json` holds `"routing": "jsq"`.

### Warm GPU Pool (POOL=1)
Use this when single A100 nodes are slow to get. `hpc/pool.sbatch` collects `POOL_SIZE` (default 5) single A100 replicas, keeps every replica that no run is using busy with filler requests from `loadtest/prompts.json` (128 output tokens, one at a time with a 1 s pause; `FILLER_CONCURRENCY` and `FILLER_PAUSE_S` change it), and starts the study once all are healthy. During a run, a scale up moves a loaded pool replica into the router and a scale down gives it back, so scale ups take seconds instead of a cold start. When the study's control jobs are gone the pool cancels its replicas and exits.

```bash
sed -i 's/^MAX_REPLICAS=.*/MAX_REPLICAS=5/' config/relay.env   # match the pool size
sbatch hpc/pool.sbatch jsq
squeue -u $USER                 # relay-poolmgr running, relay-pool replicas queued or running
tail -f logs/pool-<job id>.out  # one status line a minute: queued/running, healthy, in experiment, filler
# GPU use of one pool replica:
srun --jobid=<relay-pool job id> --overlap nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv
```

What changes in the results: `meta.json` has `"pool": true`; `events.json` shows `SCALE_UP_POOL` and `SCALE_DOWN_POOL` instead of Slurm submits; `replicas_ready` in `timeseries.csv` counts only replicas in the run, so GPU hours from it are the run's share. The GPU hours of holding the pool, and the cold start of every pool replica (submit, running, healthy), are in `results/hpc/pool/pool_<job id>.json`. Say in the report that pooled runs measure scaling without cold starts.

Stop everything: `scancel -u $USER -n relay-poolmgr,relay-pool,relay-ctrl`.

---

## 6. Emergency Cleanup

Stop all running control and replica jobs immediately so you do not burn GPU hours:

```bash
scancel -u $USER -n relay-ctrl
scancel -u $USER -n relay-vllm
scancel -u $USER -n relay-poolmgr,relay-pool
rm -f /scratch/$USER/relay/registry/*
squeue -u $USER
```

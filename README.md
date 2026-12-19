# Relay: cold-start- and queue-aware autoscaling for LLM inference

Relay serves **Qwen2.5-7B-Instruct** with **vLLM** on NYU HPC Burst (Slurm, NVIDIA A100) and compares four ways
to add and remove GPU replicas, and to route requests to them, under real bursty traffic.

NYU Courant, CSCI-GA 3033-085 Cloud and Machine Learning, Fall 2026.
Team: Manav Hemal Parikh, Tanay Dave, Ojashvi Saxena.

| | |
|---|---|
| Final report | [`report/Relay_Report.pdf`](report/Relay_Report.pdf); source [`report/main.tex`](report/main.tex) (one self-contained LaTeX file; compiles in Overleaf, no image files) |
| Presentation slides | [`presentation/Relay_Presentation.pdf`](presentation/Relay_Presentation.pdf) |
| Live demo | <https://relay-live-demo.vercel.app/analysis/live_demo.html> (browser replay of the recorded runs of E1 to E8; source: [`analysis/live_demo.html`](analysis/live_demo.html), deployed from [manavparikh2203/relay-live-demo](https://github.com/manavparikh2203/relay-live-demo)) |
| Raw results | [`results/hpc/`](results/hpc/): 36 runs, one folder each |
| Every file explained | [`docs/FILES.md`](docs/FILES.md) |

---

## Contents

1. [What Relay compares](#1-what-relay-compares)
2. [Main results](#2-main-results)
3. [How it works](#3-how-it-works)
4. [Repository layout](#4-repository-layout)
5. [Setup on NYU HPC Burst](#5-setup-on-nyu-hpc-burst)
6. [Running experiments](#6-running-experiments)
7. [Reproducing the report's experiments](#7-reproducing-the-reports-experiments)
8. [Results and analysis](#8-results-and-analysis)
9. [Checks without a GPU](#9-checks-without-a-gpu)
10. [Datasets](#10-datasets)
11. [Settings](#11-settings)
12. [Troubleshooting](#12-troubleshooting)
13. [GCP design (not used for results)](#13-gcp-design-not-used-for-results)

---

## 1. What Relay compares

| Design | Scales on | Router |
|---|---|---|
| **A**: CPU (Kubernetes HPA rule) | CPU use of the vLLM processes, target 60% | round robin |
| **B**: queue (KEDA rule) | waiting requests per replica, threshold 5 | round robin |
| **C1**: TAP-Scale | KV-cache use + waiting requests and their trend, projected one cold start ahead | round robin |
| **C2**: TAP-Scale + central queue | same controller as C1 | one central first-come-first-served queue; the oldest request goes to the replica with the lowest load, KV-cache and age score |

Every design runs between 1 and a maximum number of replicas. The autoscaler checks every 15 s and adds at most one replica per check.
Each replica is one Slurm job with one A100.

## 2. Main results

All numbers are from `results/hpc/` and are recomputed by `analysis/report_metrics.py`. The report defines each metric and gives its denominator.

| Workload | A | B | C1 | C2 |
|---|---|---|---|---|
| Azure conversation, 1 hour, up to 10 GPUs: requests served within 2 s | 0.0% | 64.3% | **89.0%** | 88.2% |
| Azure conversation, 12 min, up to 3 GPUs: requests completed | 8.8% | 18.3% | 30.5% | **65.4%** |
| ShareGPT, 1 hour, up to 10 GPUs: requests completed | 34.6% | 51.8% | 55.3% | **60.3%** |

- **CPU never scales.** Under A, the vLLM processes' CPU use stays far below 60% while the GPU is saturated.
- **Routing matters as much as scaling.** C2 completes up to 2.1× as many requests as C1 with the same controller and the same GPUs.
- **The scale-down window needs care.** A 120 s cooldown made the queue-driven policies remove GPUs they had just started. A 400 to 450 s window removed most of this oscillation for TAP-Scale, served 5 to 8 points more requests, and used 3 to 18% less allocated GPU time.
- **Cold starts are slow.** A new replica needs a median of 240 s to become ready: 90 s for Slurm to start the job, then about 150 s to load the model.

## 3. How it works

```
                 Control job (one Slurm job)                              GPU replica jobs (1 A100 each)
 ┌────────────────────────────────────────────────────────┐            ┌──────────────────────────────┐
 │ loadtest/replay_azure.py ──HTTP──► hpc/router.py (RR)   │ ─requests─►│ vLLM replica 1 (baseline)    │
 │   (sends each request at        or hpc/router_jsq.py (C2) │            │ vLLM replica 2               │
 │    its trace time)                                     │            │ ...                          │
 │ hpc/autoscaler.py ── every 15 s: /health, /metrics ─────────────────►│ vLLM replica n (n <= max)    │
 │   A / B / C rule ── sbatch / scancel ──► Slurm ─────── starts/stops ─►└──────────────────────────────┘
 └────────────────────────────────────────────────────────┘                 │ each writes host:port to
                         ▲  router and autoscaler read the registry          ▼
                         └────────────── registry folder on /scratch (one file per replica)
```

One run is one `sbatch hpc/control.sbatch <study> <strategy> <pattern> <repeat>`. The control job:

1. loads `config/relay.env`; a setting given on the command line wins;
2. starts the router;
3. starts the baseline replica (`hpc/vllm_replica.sbatch`) and waits until vLLM answers `/health`;
4. starts the autoscaler and then the trace replay;
5. when the replay ends, writes `meta.json`, `timeseries.csv` and `events.json` and cancels all of the run's replicas. An exit trap does this even if the job is killed.

`hpc/control_gpu.sbatch` takes the same arguments. It runs the control processes on the baseline replica's A100 node instead of a CPU node, which avoids system cancellations of long CPU jobs. It was used for the one-hour Azure runs.

## 4. Repository layout

| Path | What it is |
|---|---|
| `hpc/` | Everything that runs on Burst: `control.sbatch`, `control_gpu.sbatch` (one run), `vllm_replica.sbatch` (one GPU replica), `autoscaler.py` (A, B, C), `router.py` (round robin), `router_jsq.py` (C2 central queue), `run_study.sh` (a chain of runs), `relay_env.sh` (settings), `download_model.sh`, `router_selftest.sh`, `run_ab_once.sh` |
| `loadtest/` | `replay_azure.py` (trace replay client used for all results), `locustfile.py` (synthetic steady, ramp and spike shapes), `mock_server.py` (fake vLLM for testing), `smoke_test.py`, `prompts.json` |
| `datasets/` | `prepare_azure.py`, `prepare_sharegpt.py`, the prepared replay files (`azure/`, `sharegpt/`) and the raw downloads split into parts (`raw_parts/`, joined by `join_raw.sh`) |
| `analysis/` | `report_metrics.py` (every number in the report), `relay_data.py`, `coldstart.py`, `make_charts.py`, notebook, `live_demo.html` |
| `results/hpc/` | One folder per run (Section 8) |
| `report/main.tex`, `report/Relay_Report.pdf` | Final report (LaTeX source and PDF) |
| `presentation/Relay_Presentation.pdf` | Presentation slides |
| `config/relay.env.example` | Every setting. Copy it to `config/relay.env`, which is never committed |
| `k8s/`, `scripts/gcp/`, `monitoring/`, `docs/RUN_ON_GCP.md` | GKE design (HPA, KEDA, Prometheus); not used for results (Section 13) |
| `research_direction/` | Early offline simulator of TAP-Scale, written before the live controller in `hpc/autoscaler.py`; not used for results |
| `scripts/check_local.sh` | Every check that needs no GPU and no cloud account |
| `docs/FILES.md` | 2 to 3 lines on every file |

## 5. Setup on NYU HPC Burst

**You need:** an NYU HPC account on the course allocation `csci_ga_3033_085-2026fa`, a Burst shell (Open OnDemand → Clusters → Burst Shell Access, or `ssh` to the Burst login node), and about 30 GB free in `/scratch/$USER` for the container image and model weights.

All commands run on the Burst login shell, from the repo root.

```bash
# 1. Get the code
cd ~
git clone https://github.com/tanaydave/Relay-Cloud-ML.git
cd Relay-Cloud-ML

# 2. Settings: copy the template and put in your NetID (vLLM is already pinned to v0.6.3.post1)
cp config/relay.env.example config/relay.env
sed -i "s/REPLACE_WITH_YOUR_NETID/$USER/g" config/relay.env
chmod +x hpc/*.sh scripts/*.sh datasets/*.sh

# 3. Python environment in /scratch (home has a small quota)
python3 -m venv /scratch/$USER/relay_env
source /scratch/$USER/relay_env/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

# 4. One time: pull the vLLM container as an Apptainer image and download Qwen2.5-7B-Instruct to /scratch
bash hpc/download_model.sh
```

**Step 4 succeeded** when it prints `model ready at /scratch/<netid>/models/Qwen2.5-7B-Instruct`. It downloads about 25 GB, so it can take 15 minutes or more.

Activate the environment in every new shell: `source /scratch/$USER/relay_env/bin/activate`.

### Test one GPU replica (about 5 minutes, uses one A100)

```bash
sbatch hpc/vllm_replica.sbatch            # prints: Submitted batch job <id>
squeue -u $USER                           # wait for state R
tail -f logs/vllm-<id>.out                # wait for: Application startup complete
ep=$(cat /scratch/$USER/relay/registry/<id>)   # host:port the replica registered
curl -s http://$ep/v1/completions -H 'Content-Type: application/json' \
  -d '{"model":"Qwen/Qwen2.5-7B-Instruct","prompt":"Hello","max_tokens":16}'
scancel <id>                              # always release the GPU
```

**It works** when `curl` returns JSON with a `choices` field. The model loads in about 2.5 minutes after the job starts.

### Test the routers without a GPU (about 2 minutes)

```bash
bash hpc/router_selftest.sh
```

This starts fake vLLM servers and checks round robin, the C2 central queue, cancellation and the new-replica bonus. **It works** when every line says PASS.

## 6. Running experiments

### One run

```bash
sbatch hpc/control.sbatch <study> <strategy> <pattern> <repeat> [threshold]
#   study:    a results subfolder name, e.g. hour, c2, sweep
#   strategy: a | b | c1 | c2      (c is the same as c1)
#   pattern:  azure_conv, azure_code, sharegpt          (720 s)
#             azure_conv_1h, azure_code_1h, sharegpt_1h (1 hour)
#             steady, ramp, spike                       (synthetic Locust shapes)
#   repeat:   1, 2, ...
```

Override any setting for one run by putting it in front, for example:

```bash
MAX_REPLICAS=10 COLD_START_S=300 sbatch hpc/control.sbatch hour c2 sharegpt_1h 1
```

**The run succeeded** when `results/hpc/<study>/<run>/` contains `meta.json`, `requests.csv`, `timeseries.csv` and `events.json`.
A 720 s run takes about 20 minutes. A one-hour run takes about 70 minutes, plus the time spent waiting in the Slurm queue.

### A whole study

```bash
bash hpc/run_study.sh <study>      # e.g. hour, c2, azure, azure_code, sharegpt, sweep
bash hpc/run_study.sh --help       # every study and option
```

The runs of a study go one at a time, as a Slurm dependency chain, so you can log out after submitting.
Runs that already have `requests.csv` are skipped, so the script is safe to rerun.
Give different `CHAIN=name` values to run two studies side by side.

### Watch and stop

```bash
squeue -u $USER                          # relay-ctrl-* = control jobs, relay-vllm-* = replicas
tail -f logs/control-<jobid>.out         # progress of one run
tail -f logs/autoscaler-<jobid>.log      # every 15 s decision

# stop everything and release all GPUs (cancels every relay-* job of yours)
squeue -u $USER -h -o '%i %j' | awk '$2 ~ /^relay-/ {print $1}' | xargs -r scancel
```

## 7. Reproducing the report's experiments

The experiment map table in the report lists every setting. These commands reproduce each experiment. Each one writes into the folder shown.

| Exp. | What | Command | Folder |
|---|---|---|---|
| E1 | Azure conv, 720 s, max 3 GPUs | `MAX_REPLICAS=3 COLD_START_S=60 ROUTER_CANCEL_ON_DISCONNECT=0 sbatch hpc/control.sbatch azure <a\|b\|c> azure_conv 1`, and the same with `c2` and study `c2` | `azure/`, `c2/` |
| E2 | ShareGPT, 720 s, max 3 GPUs | as E1 with pattern `sharegpt` | `sharegpt/`, `c2/` |
| E3 | ShareGPT, 1 hour, max 10 GPUs | B, C1, C2: `MAX_REPLICAS=10 COLD_START_S=300 SCALE_DOWN_WINDOW_S=400 ROUTER_CANCEL_ON_DISCONNECT=1 RESULTS_STUDY=hour_sdw400 sbatch hpc/control_gpu.sbatch hour <b\|c1\|c2> sharegpt_1h 1`; A: `MAX_REPLICAS=10 COLD_START_S=300 SCALE_DOWN_WINDOW_S=120 ROUTER_CANCEL_ON_DISCONNECT=1 sbatch hpc/control_gpu.sbatch hour a sharegpt_1h 1` | `hour_sdw400/`, `hour/` (A) |
| E4 | Azure conv, 1 hour, max 10 GPUs | `MAX_REPLICAS=10 COLD_START_S=300 SCALE_DOWN_WINDOW_S=400 ROUTER_CANCEL_ON_DISCONNECT=1 sbatch hpc/control_gpu.sbatch hour <a\|b\|c1\|c2> azure_conv_1h 1` (build the 1-hour trace first, Section 10) | `hour/` |
| E5 | Scale-down window 120 / 400 / 450 s | 120 s: `PATTERNS=sharegpt_1h STRATEGIES="b c1 c2" bash hpc/run_study.sh hour`; 400 s: the E3 runs; 450 s: `MAX_REPLICAS=10 COLD_START_S=300 SCALE_DOWN_WINDOW_S=450 ROUTER_CANCEL_ON_DISCONNECT=1 RESULTS_STUDY=hour_sdw450 sbatch hpc/control.sbatch hour <c1\|c2> sharegpt_1h 1` | `hour/`, `hour_sdw400/`, `hour_sdw450/` |
| E6 | C2 horizon sweep | `MAX_REPLICAS=3 COLD_START_S=<180\|220\|300> ROUTER_CANCEL_ON_DISCONNECT=0 RESULTS_STUDY=tcold/tcold_<T> sbatch hpc/control.sbatch c2 c2 azure_conv 1` | `tcold/` |
| E7 | B threshold sweep | `MAX_REPLICAS=5 ROUTER_CANCEL_ON_DISCONNECT=0 sbatch hpc/control.sbatch sweep b azure_conv 1 <2\|5\|10>` | `sweep/` |
| E8 | Azure code | max 3: `MAX_REPLICAS=3 COLD_START_S=<60\|300> ROUTER_CANCEL_ON_DISCONNECT=0 sbatch hpc/control.sbatch azure_code <a\|b\|c> azure_code 1`; max 7: the same with `MAX_REPLICAS=7 ROUTER_CANCEL_ON_DISCONNECT=1 RESULTS_STUDY=azure_code_max7` | `azure_code/`, `azure_code_max7/` |

Every run's `meta.json` records the exact settings and Git commit it ran with. Use those values if a table and this list ever disagree.
The earliest runs (E1 and E2 A, B, C; E7) were made before `meta.json` recorded settings, with an older router that never cancels requests (same as `ROUTER_CANCEL_ON_DISCONNECT=0`). The E8 C runs carry an `_h60` or `_h300` suffix, which the current scripts do not add.
Each configuration ran once. Results on a shared cluster vary from run to run (report Section 8, E7).

## 8. Results and analysis

### Run folder

```
results/hpc/<study>/<strategy>_<pattern>_r<repeat>[_c1|_c2|_t<threshold>]/
  meta.json        every setting, Slurm job id, Git commit, start and end time
  requests.csv     one row per request: start, ttft_s, latency_s, ok
  timeseries.csv   every 15 s: replicas_ready, waiting, running, cpu, KV-cache use, router queue
  events.json      every scale action and job state change (submit, running, healthy, cancel, held)
```

`ok = 1` means HTTP 200, at least one streamed token, and the full answer within the client's 120 s timeout.

### Recompute the report's numbers (standard library only, a few seconds)

```bash
python3 analysis/report_metrics.py                        # all runs → results/hpc/report_metrics.csv
python3 analysis/report_metrics.py --filter hour_sdw450   # one study
```

This prints completion, SLO attainment (2, 10 and 30 s), p50 and p95 TTFT and latency, ready and allocated GPU-hours, peak queue and scale actions for each run, and then the cold-start breakdown over all 177 scale-ups.
**It works** when the last lines show `total n=177 ... median 240`.

### Charts and notebook

```bash
python3 analysis/coldstart.py --platform hpc     # results/hpc/coldstart.csv, one row per scale-up
python3 analysis/make_charts.py --platform hpc   # PNG charts in analysis/figures/
jupyter notebook analysis/relay_analysis.ipynb
```

The report's charts are drawn by pgfplots inside `report/main.tex` from these same run files, so the report needs no image files.

## 9. Checks without a GPU

These run on any laptop and cost nothing:

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
bash scripts/check_local.sh --quick   # syntax of every script, Python compile, k8s templates, secrets not tracked
bash scripts/check_local.sh           # also: mock vLLM server + load test + analysis on synthetic data
```

**It works** when every line says PASS. The synthetic numbers only test the code; they are not results.

## 10. Datasets

| Workload | Source | File | Prepared by |
|---|---|---|---|
| `azure_conv`, `azure_code` (720 s) | Azure LLM Inference Trace 2024, 15 May 2024, squeezed 120×, thinned to 20 req/s | `datasets/azure/*_720s_20rps.jsonl.gz` (committed) | `datasets/prepare_azure.py` |
| `azure_conv_1h`, `azure_code_1h` | same day, squeezed 24× | `datasets/azure/*_3600s_20rps.jsonl.gz` (**not committed**: over GitHub's 100 MB limit) | `datasets/prepare_azure.py --duration-s 3600` |
| `sharegpt`, `sharegpt_1h` | ShareGPT V3, first turns, vLLM benchmark filters (52,129 prompts); 15 req/s with a 60 req/s surge | `datasets/sharegpt/sharegpt_v3_first_turns.jsonl.gz` (committed) | `datasets/prepare_sharegpt.py` |

The Azure trace has no prompt text, only token counts. Each prompt is cut from real ShareGPT text to the exact trace length and checked with the Qwen2.5 tokenizer.

**Build the one-hour Azure traces** before running E4 (about 10 minutes):

```bash
bash datasets/join_raw.sh                                   # raw files from datasets/raw_parts/ → datasets/raw/, checks SHA-256
python3 datasets/prepare_azure.py --trace conv --duration-s 3600
python3 datasets/prepare_azure.py --trace code --duration-s 3600
python3 loadtest/replay_azure.py --trace azure_conv_1h --max-len 8192 --check-only   # should end without errors
```

The same seed always gives the same file. Every prepared file has a `.json` next to it with every setting and the raw file's checksum.

## 11. Settings

Every setting is in `config/relay.env.example`, each with a comment. The most important:

| Setting | Default | Meaning |
|---|---|---|
| `MODEL_ID` | `Qwen/Qwen2.5-7B-Instruct` | model served by every replica |
| `VLLM_TAG` | `v0.6.3.post1` | vLLM container image; all results used this tag |
| `MAX_MODEL_LEN` | 8192 | context limit (prompt + answer) |
| `MIN_REPLICAS`, `MAX_REPLICAS` | 1, 3 | replica range (the one-hour runs use 10) |
| `CHECK_INTERVAL_S` | 15 | autoscaler period |
| `SCALE_DOWN_WINDOW_S` | 120 | minimum time between two removals |
| `CPU_TARGET_PERCENT` | 60 | Strategy A target |
| `QUEUE_THRESHOLD` | 5 | Strategy B: waiting requests per replica |
| `COLD_START_S` | 60 | Strategy C horizon T_cold (the one-hour runs use 300) |
| `ROUTER_CANCEL_ON_DISCONNECT` | 1 | 1: abort a request on vLLM when the client gives up |
| `C2_SLOTS`, `C2_NEW_BONUS`, `C2_NEW_WINDOW_S`, `C2_QUEUE_TIMEOUT_S` | 256, 0.3, 120, 110 | C2 router: slots per replica, new-replica bonus, its fade time, router queue timeout |

The Slurm account and partitions (`c12m85-a100-1` for replicas, `n2c48m24` for control jobs) are in the `#SBATCH` lines of `hpc/*.sbatch`.

## 12. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `squeue` shows a replica `PD` with reason `(launch failed requeued held)` or "user env retrieval failed" | Burst failed to start the node. The autoscaler releases or replaces such jobs on its own (`JOB_HELD_*` in `events.json`). For a job you started yourself: `scancel <id>` and submit it again |
| A control job ends early, cancelled by user 0 | System cancellation of a long CPU job. Use `hpc/control_gpu.sbatch` with the same arguments |
| `sqlite3.DatabaseError: database disk image is malformed` in a replica log | Old shared Outlines cache. Already fixed: each replica uses `/tmp/outlines-$SLURM_JOB_ID` |
| `trace ... is missing` | A one-hour Azure trace was not built. See Section 10 |
| Replica never becomes healthy | Check `logs/vllm-<id>.out`. Usually the model or image path in `config/relay.env` is wrong. Rerun `bash hpc/download_model.sh` |
| GPUs still held after a run | `squeue -u $USER`, then cancel the `relay-*` jobs (Section 6, "Watch and stop") |

## 13. GCP design (not used for results)

We first designed Relay for Google Kubernetes Engine: vLLM as a Deployment, HPA for Strategy A, KEDA for Strategy B, and kube-prometheus-stack for metrics.
GPU quota for L4s was denied, and one A100 split into three MIG slices could not test real multi-GPU scaling.
On Dec 3, 2026 the team moved every experiment to NYU HPC Burst. There, `hpc/autoscaler.py` applies the same HPA and KEDA rules and calls `sbatch` and `scancel` where Kubernetes would create and delete pods.
The report (Section 4) explains this choice and maps each Kubernetes component to its Slurm counterpart.
The GKE files (`k8s/`, `scripts/gcp/`, `monitoring/`, `docs/RUN_ON_GCP.md`) are kept to document that design. They never ran on a real cluster.

## Data sources and licences

- Azure LLM Inference Trace 2024, Microsoft, CC-BY 4.0: <https://github.com/Azure/AzurePublicDataset>
- ShareGPT V3 (`anon8231489123/ShareGPT_Vicuna_unfiltered`), Hugging Face
- Qwen2.5-7B-Instruct, Qwen team, Apache 2.0
- vLLM, Apache 2.0

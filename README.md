# Relay: Autoscaling LLM Inference

Relay serves one language model, `Qwen/Qwen2.5-1.5B-Instruct` in FP16, with vLLM, and compares two ways of
adding and removing GPU replicas as traffic changes. NYU Cloud and Machine Learning course project, 3 people.

**Research question:** does scaling on waiting requests keep response times low with fewer GPU hours than
scaling on CPU use?

| | |
| --- | --- |
| Presentation | Dec 10, 2026 |
| Final report and code | Dec 18, 2026 |
| Platform for all results | NYU HPC Burst (Slurm, A100 GPUs) |
| Project rules | [`CLAUDE.md`](CLAUDE.md): scope, experiment spec, conventions. Wins when docs disagree. |

---

## Contents

1. [Where things stand](#1-where-things-stand)
2. [How we work together](#2-how-we-work-together)
3. [The experiment](#3-the-experiment)
4. [Dataset: Azure LLM Inference Trace 2024](#4-dataset-azure-llm-inference-trace-2024)
5. [Running on NYU HPC](#5-running-on-nyu-hpc)
6. [Analysing results](#6-analysing-results)
7. [Repository layout](#7-repository-layout)
8. [Other work in the repo](#8-other-work-in-the-repo)

---

## 1. Where things stand

Last updated Dec 3, 2026.

| Piece | Status |
| --- | --- |
| vLLM replica on an HPC A100 | Works (`hpc/vllm_replica.sbatch`) |
| HPC router, autoscaler, control job | Built; first runs done (`results/hpc/`) |
| Saved results for analysis | **Open:** runs write `requests.csv` only. The analysis also needs `meta.json`, `timeseries.csv` and `events.json` (see section 6) |
| Traffic settings | **Open:** `loadtest/locustfile.py` uses a 120 user spike and 512 output tokens; the spec in `CLAUDE.md` says 60 users and 128 tokens. Team to decide, then make both match |
| Calibration of thresholds | To do, before the main study |
| Main study (18 runs) | To do |
| Azure trace replay files | Prepared: conversation and coding, May 15 squeezed into 720 s (`datasets/azure/`) |
| Azure replay in the load test | Not built yet: needs a traffic shape that sends requests at their trace times |
| ShareGPT v3 prompts | Downloaded and prepared: 52,129 real prompts in `datasets/sharegpt/` |
| Analysis and charts | Built (`analysis/`), tested on synthetic data |
| GCP version | Tried, not used for results (section 8) |

### Pending Tasks & Sensitivity Studies
1. **Finish 3-strategy ShareGPT v3 runs (`a`, `b`, `c`):** `bash hpc/run_study.sh sharegpt` (currently running on `Qwen/Qwen2.5-7B-Instruct`, `MAX_REPLICAS=5`).
2. **Run 3-strategy Azure 2024 trace runs (`azure_conv`, `azure_code`):** `bash hpc/run_study.sh azure`.
3. **SLO TTFT Sensitivity Study (`{1s, 2s, 5s, 10s}`):** Post-process `requests.csv` across runs to compare SLO violation rates under tighter vs. relaxed TTFT targets (no extra GPU runs needed).
4. **Queue Threshold Sweep (`{2, 5, 10, 50}`):** Test Strategy B sensitivity to `QUEUE_THRESHOLD` (`sbatch --export=ALL hpc/control.sbatch sweep b sharegpt 1 <threshold>`).
5. **Run Analysis & Cold-Start Breakdown:** `python3 analysis/coldstart.py --platform hpc` and `python3 analysis/make_charts.py --platform hpc`.
6. **Queue-Aware Routing (JSQ):** built (`hpc/router.py --routing jsq`, or `ROUTING=jsq` for a run). Still to run: `bash hpc/run_study.sh jsq` (Strategy C, round robin vs JSQ, ShareGPT and both Azure traces).

---

## 2. How we work together

- **One shared branch: `main`.** Make a short branch for each change, open a pull request, and have one teammate look before merging.
- **Never commit** `config/relay.env`, keys or tokens. Copy `config/relay.env.example` to `config/relay.env` and fill in your own NetID.
- **Results are committed:** one folder per run under `results/hpc/`. Do not edit a finished run; delete the folder and rerun instead.
- **GPU hours:** the course account has 300. Cancel what you start: `scancel -u $USER -n relay-vllm`.
- **New files** get a 2 to 3 line entry in [`docs/FILES.md`](docs/FILES.md), so anyone can explain any file.

---

## 3. The experiment

### Three strategies
All three run with 1 to 3 replicas, a check every 15 s, and a 120 s wait before scaling down.

| Strategy | Scales on | Scales up when |
| --- | --- | --- |
| **A, resource based** (like Kubernetes HPA) | average CPU use of the vLLM replicas | above 60 percent (set after calibration) |
| **B, load based** (like KEDA) | `sum(vllm:num_requests_waiting)` per replica | more than 5 waiting per replica |
| **C, token-aware predictive (TAP-Scale)** | `vllm:gpu_cache_usage_perc` ($\Omega$) + EWMA velocity $\hat{\Omega}(t + T_{\text{cold}})$ | projected $\hat{\Omega} > 0.80$ (60s ahead of cold start) |

### Real Dataset Workloads & Traffic Routing (Primary Evaluation)
Instead of artificial step-function user spikes, our primary 3-strategy evaluation replays real production arrival timestamps and token-length distributions across **3 dataset workloads**:

| Test / Workload | Source & File | Traffic & Token Profile | Length |
| :--- | :--- | :--- | :--- |
| **`azure_conv`** | `datasets/azure/azure_conv_20240515_24h_in_720s_20rps.jsonl.gz` | 24h Azure Conversation trace squeezed to 720s (~20 RPS, 2× daily swing; prefill-heavy: median 998 prompt / 40 answer tokens) | 720 s |
| **`azure_code`** | `datasets/azure/azure_code_20240515_24h_in_720s_20rps.jsonl.gz` | 24h Azure Coding trace squeezed to 720s (~20 RPS, 12× swing from 4 to 46 RPS; high burstiness) | 720 s |
| **`sharegpt`** | `datasets/sharegpt/sharegpt_v3_first_turns.jsonl.gz` | 52,129 real ChatGPT first-turn prompts (decode-heavy: median 28 prompt / 251 answer tokens) | configurable |

**How traffic is routed into the model:**
1. **Timestamp-Accurate Dispatch (`loadtest/replay_azure.py`):** Reads the prepared `.jsonl.gz` trace and fires each request asynchronously at its exact `offset_s` arrival timestamp—even if earlier requests are still running—preserving real Poisson bursts and daily curves.
2. **Exact Token Reproduction:** Each request is sent to `/v1/completions` (`stream=True`, `temperature=0`, `max_tokens=generated_tokens`, `ignore_eos=True`) using real ShareGPT text sliced to exact `ContextTokens`.
3. **Health-Checked Round-Robin Proxy (`hpc/router.py`):** Every 5 s, the router reads `/scratch/$USER/relay/registry/`, checks `/health` on each active Slurm A100 replica, and round-robins streaming requests across healthy GPUs while `hpc/autoscaler.py` polls `/metrics` every 15 s and scales replicas via `sbatch`/`scancel`.

*(Synthetic Locust shapes `steady` [8 users, 600s], `ramp` [2→60 users, 600s], and `spike` [4→60→4 users, 720s] remain in `loadtest/locustfile.py` for calibration and baseline checks.)*

### Studies
1. **3-Strategy Azure Evaluation (`hpc/run_study.sh azure`):** strategies `a`, `b`, `c` × `azure_conv`, `azure_code`.
2. **Main Synthetic Study (`hpc/run_study.sh main` / `main3`):** strategies `a`, `b` (and `c`) × `steady`, `ramp`, `spike` × 3 repeats.
3. **Cold start breakdown:** for every scale up, how long went to the Slurm queue (`CF`/`PD`) and to loading the model.
4. **Threshold sweep:** strategy `b`, spike, thresholds 2, 5 and 10 × 2 repeats.

### What we measure
SLO violation rate (share of requests whose time to first token is over 2 s), p50 and p95 latency, failed
requests, time to scale, and GPU hours. Exact definitions: the docstring of `analysis/relay_data.py`.

---

## 4. Dataset: Azure LLM Inference Trace 2024

We use the production trace that Microsoft published with the **DynamoLLM** paper, so one traffic pattern
comes from real users instead of a made-up shape.

- **Paper:** Stojkovic, Zhang, Goiri, Torrellas, Choukse. *DynamoLLM: Designing LLM Inference Clusters for
  Performance and Energy Efficiency.* HPCA 2025. [arXiv 2408.00741](https://arxiv.org/abs/2408.00741)
- **Data:** [Azure/AzurePublicDataset, AzureLLMInferenceDataset2024](https://github.com/Azure/AzurePublicDataset/blob/master/AzureLLMInferenceDataset2024.md),
  CC-BY license. Two CSV files, conversation (`AzureLLMInferenceTrace_conv_1week.csv`) and coding
  (`AzureLLMInferenceTrace_code_1week.csv`), collected May 2024.
- **Columns:** `TIMESTAMP` (when the request arrived), `ContextTokens` (prompt length), `GeneratedTokens`
  (answer length). No prompt text, for privacy.

### What the conversation trace looks like
Measured by us on Dec 3, 2026 from the full file (1.1 GB):

| | |
| --- | --- |
| Requests | 27.3 million, May 12 to 18, 2024 |
| Arrival rate | 45 per second on average; per minute, 17 to 85 per second |
| Daily cycle | about 33 per second at night (UTC) up to 59 per second in the afternoon |
| Fastest change | 1.7× within 15 minutes; no sudden spikes at minute scale |
| Prompt length | median 937 tokens, mean 1,634, 99th percentile 6,654 |
| Answer length | median 40 tokens, mean 106, 99th percentile 693 |
| Fits in 4,096 tokens (prompt + answer) | 90.3 percent of requests |

Real requests are mostly **long prompts with short answers**, unlike our fixed 128 token test requests,
and real traffic changes **slowly** over the day. Both are reasons to test on it next to the spike pattern.

Prepared replay files are in `datasets/azure/` (`azure_conv_20240515_24h_in_720s_20rps.jsonl.gz` and `azure_code_20240515_24h_in_720s_20rps.jsonl.gz`, built by `datasets/prepare_azure.py`).
The coding trace changes 12× over the squeezed day (4 to 46 requests per second), the conversation trace only 2×.

### How we will replay it
1. **Shorter and smaller:** a full day of traffic squeezed into about 12 minutes, keeping a random share of requests
   so the busiest part needs about 3 replicas. Arrival order, the daily shape and every token length stay real.
2. **Exact prompt lengths without the text:** vLLM's `/v1/completions` accepts a prompt as a list of token IDs,
   so each request sends `ContextTokens` random token IDs and asks for exactly `GeneratedTokens` tokens
   (`max_tokens` plus `ignore_eos`).
3. **Requests arrive on schedule:** each request is sent at its scheduled time, even if earlier ones are still running,
   which is how real users arrive.
4. **Long prompts:** raise `MAX_MODEL_LEN` to 8,192 (keeps about 99 percent), and record the rest as dropped.

Every choice (time window, how much time is squeezed, share kept, cap) is saved next to the replay file and in
each run's `meta.json`. The 1.1 GB source file is not committed; only the small replay file is.

### ShareGPT v3 (downloaded and prepared)
Real ChatGPT conversations (`datasets/sharegpt/sharegpt_v3_first_turns.jsonl.gz`, 52,129 kept first-turn requests, Apache-2.0) filtered like vLLM's `benchmark_serving.py`: median prompt 28 tokens, median answer 251 tokens (decode-heavy, complementing Azure's prefill-heavy trace). Rebuild with `pip install tokenizers && python3 datasets/prepare_sharegpt.py`.

---

### Full raw downloads (`datasets/raw_parts/`)
The three original files are also in the repo, gzip compressed and split into pieces under GitHub's 100 MB limit
(7 pieces, 521 MB). Rebuild them in `datasets/raw/` with `bash datasets/join_raw.sh`; it checks every file against
`datasets/raw_parts/SHA256SUMS`.

| File | Size | Pieces |
| --- | --- | --- |
| `AzureLLMInferenceTrace_conv_1week.csv` | 1.1 GB, 27.3 million requests | 3 |
| `AzureLLMInferenceTrace_code_1week.csv` | 692 MB, 16.8 million requests | 2 |
| `ShareGPT_V3_unfiltered_cleaned_split.json` | 673 MB, 94,145 conversations | 2 |

## 5. Running on NYU HPC

Full step-by-step guide: **[`docs/RUN_ON_NYU_HPC.md`](docs/RUN_ON_NYU_HPC.md)**. The short version:

| Step | Command | Done when |
| --- | --- | --- |
| 1. Get the code | `git clone` the repo, or `git pull origin main` | |
| 2. Settings | `cp config/relay.env.example config/relay.env`, set `NETID` and `VLLM_TAG` | |
| 3. Python packages | `pip install --user -r requirements.txt` | |
| 4. Image and model, once | `bash hpc/download_model.sh` | it prints `model ready at ...` |
| 5. Test one GPU replica | `sbatch hpc/vllm_replica.sbatch`, then `tail -f logs/vllm-*.out` | `Application startup complete`; then `scancel` it |
| 6. One run | `sbatch hpc/control.sbatch main b spike 1` | a folder in `results/hpc/main/` |
| 7. Strategy A and B once | `bash hpc/run_ab_once.sh` | two folders, about 26 minutes |
| 8. Whole main study | `bash hpc/run_study.sh main` | 18 folders |

Watch with `squeue -u $USER`. Stop everything: `scancel -u $USER -n relay-ctrl; scancel -u $USER -n relay-vllm`.

---

## 6. Analysing results

```bash
pip install -r requirements.txt
python3 analysis/coldstart.py --platform hpc        # results/hpc/coldstart.csv, one row per scale up
python3 analysis/make_charts.py --platform hpc      # charts in analysis/figures/, summary tables
```

The analysis reads every run folder under `results/hpc/<study>/<run>/` that has all four files:

| File | Contents |
| --- | --- |
| `meta.json` | all settings, start and end times, git commit, platform |
| `requests.csv` | `start, ttft_s, latency_s, ok` per request |
| `timeseries.csv` | every 15 s: `time, replicas_ready, waiting, running, cpu, gpu_nodes, p95_ttft` |
| `events.json` | when each replica job was submitted, started and became healthy (format: docstring of `analysis/coldstart.py`) |

Folders without `meta.json` are skipped, so the current runs in `results/hpc/` do not show up yet.

To try the charts without real runs: `python3 analysis/make_synthetic.py`, then
`python3 analysis/make_charts.py --platform synthetic`. These numbers are fake; never report them.
`scripts/check_local.sh` runs every check that needs no GPU.

---

## 7. Repository layout

| Path | What it is |
| --- | --- |
| `CLAUDE.md` | Project rules: scope, experiment spec, conventions |
| `docs/RUN_ON_NYU_HPC.md` | Complete NYU HPC Burst runbook, step by step |
| `config/relay.env.example` | Every setting; copy to `config/relay.env` (never committed) |
| `hpc/` | Slurm jobs: `vllm_replica.sbatch` (one GPU replica), `router.py`, `autoscaler.py`, `control.sbatch` (one run), `run_study.sh`, `run_ab_once.sh`, `download_model.sh` |
| `datasets/` | Workload datasets: ShareGPT v3 prompts and Azure trace replay files (`prepare_sharegpt.py`, `prepare_azure.py`); full raw downloads in `raw_parts/`, rebuilt by `join_raw.sh` |
| `loadtest/` | `locustfile.py` (traffic shapes), `prompts.json`, `mock_server.py` (fake vLLM for testing), `smoke_test.py` |
| `analysis/` | Metric definitions, cold start breakdown, charts, notebook |
| `results/` | One folder per run, committed |
| `docs/` | `FILES.md` (every file explained), run guides, research notes |
| `k8s/`, `scripts/gcp/`, `monitoring/` | GCP attempt, not used for results |
| `research_direction/` | TAP-Scale research extension, simulation only |
| `report/` | Report and slide material |

---

## 8. Other work in the repo

### GCP attempt (not used for results)
We first designed Relay for Google Kubernetes Engine: HPA for Strategy A, KEDA for Strategy B, Prometheus for
metrics, and one A100 split into 3 MIG slices after our L4 GPU quota was denied. The team then moved every
experiment to NYU HPC. The manifests and scripts are kept in `k8s/`, `scripts/gcp/` and `monitoring/`, with the
guide in [`docs/RUN_ON_GCP.md`](docs/RUN_ON_GCP.md). They have not run on a real cluster.

### TAP-Scale research extension
`research_direction/` proposes the Strategy C autoscaler (`TAPScaleController`) that scales on how full
vLLM's GPU memory cache is and predicts demand ahead of the GPU start-up delay. Its offline discrete-event simulator is kept in `research_direction/`, while live Strategy C is wired directly into `hpc/autoscaler.py --strategy c` for real A100 testing on NYU HPC.

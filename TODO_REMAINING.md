# Relay: what is left to do

Status on Dec 17, 2026. **Report and code are due Dec 18.**
This list replaces the older `TODO.md`, which is out of date.

> **Most new code and results are on the `c2-central-queue` branch, not on `main`.**
> That branch has the C2 router, the held-job fix, `hpc/relay_env.sh`, the Azure code results and the C2 results.
> Work from `c2-central-queue` until it is merged (task 1).

## Done

| Runs | Folder | Branch |
|---|---|---|
| ShareGPT: A, B, C (Dec 4–6) | `results/hpc/sharegpt/` | `main` |
| Azure conv: A, B, C (Dec 7–8) | `results/hpc/azure/` | `main` |
| Azure code: A, B, C with horizons 60 s and 300 s, max 3 and max 7 replicas (Dec 14) | `results/hpc/azure_code/`, `results/hpc/azure_code_max7/` | `c2-central-queue` |
| C2 (Strategy C with the central-queue router) on Azure conv (Dec 17) | `results/hpc/c2/c_azure_conv_r1_c2/` | `c2-central-queue` |
| C2 on ShareGPT (Dec 17) | `results/hpc/c2/c_sharegpt_r1_c2/` | `c2-central-queue` |

**First C1 vs C2 numbers** (both runs: max 3 replicas, 60 s horizon, 120 s scale-down window; one repeat each):

| Workload | Run | Completed | TTFT ≤ 2 s | GPU-h (ready) | Max replicas |
|---|---|---|---|---|---|
| Azure conv | C1 (round robin) | 30.5% | 0.3% | 0.54 | 3 |
| Azure conv | C2 (central queue) | **65.4%** | 0.0% | 0.49 | 3 |
| ShareGPT | C1 (round robin) | 25.5% | 5.0% | 0.48 | 3 |
| ShareGPT | C2 (central queue) | **37.7%** | **7.2%** | **0.26** | 2 |

- On Azure conv, the gain comes from the router. Both runs made the same scaling decisions.
  For requests arriving after 420 s, when both runs had 3 replicas, C2 completed 86% and C1 30%.
- The ShareGPT C2 run used `ROUTER_CANCEL_ON_DISCONNECT=1`; C1 and Azure conv C2 used `0`. See task 2.

## Left to do

### 1. Merge `c2-central-queue` into `main` (code + results)
- [ ] Open a PR from `c2-central-queue` to `main`, review, and merge.
- **Note:** the branch rewrites `hpc/router_jsq.py` as the C2 router: central first-in-first-out queue, score from requests in flight + KV use + a bonus for new replicas.
  The old JSQ version on `main` is replaced; `--policy jsq` still gives plain join-shortest-queue.
- **Note:** A, B and C (C1) still use the round-robin `hpc/router.py`, as in the original runs. The strategy rules are unchanged.

### 2. ShareGPT C2: make it comparable (decide)
The ShareGPT C2 run cancelled requests on vLLM when the client gave up (`ROUTER_CANCEL_ON_DISCONNECT=1`). C1 did not.
Choose one option:
- [ ] **Rerun** with the same setting as C1 (about 20 min, up to 3 A100s), on `c2-central-queue`:
  ```bash
  mv results/hpc/c2/c_sharegpt_r1_c2 results/hpc/c2/c_sharegpt_r1_c2_cancel1
  MAX_REPLICAS=3 COLD_START_S=60 SCALE_DOWN_WINDOW_S=120 ROUTER_CANCEL_ON_DISCONNECT=0 CHAIN=c2 PATTERNS=sharegpt bash hpc/run_study.sh c2
  ```
- [ ] **Or keep it** and state the difference in the report.

### 3. One-hour runs: A, B, C1, C2 on three traces, max 10 replicas (12 runs)
Not started. Each run is about 70 min. Three chains in parallel take about 5 h and can use up to 30 A100s.
If time is short, run one chain only (`azure_conv_1h` first).

- [ ] Build the 1-hour Azure traces on Burst. The files are about 200–300 MB, too big for GitHub, so they are not committed.
  Azure is squeezed 24× (24 h into 1 h); ShareGPT 1 h stretches the same shape 5×.
  ```bash
  ssh "$HOSTNAME"; cd ~/Relay-Cloud-ML; source /scratch/$USER/relay_env/bin/activate
  git checkout c2-central-queue && git pull
  pip install tokenizers
  bash datasets/join_raw.sh
  python3 datasets/prepare_azure.py --trace conv --duration-s 3600
  python3 datasets/prepare_azure.py --trace code --duration-s 3600
  ```
- [ ] Check the traces. Each should print `over the limit: 0`:
  ```bash
  for t in azure_conv_1h azure_code_1h sharegpt_1h; do python3 loadtest/replay_azure.py --trace $t --check-only; done
  ```
- [ ] Submit, one chain per trace:
  ```bash
  MAX_REPLICAS=10 COLD_START_S=60 CHAIN=azconv   PATTERNS=azure_conv_1h bash hpc/run_study.sh hour
  MAX_REPLICAS=10 COLD_START_S=60 CHAIN=azcode   PATTERNS=azure_code_1h bash hpc/run_study.sh hour
  MAX_REPLICAS=10 COLD_START_S=60 CHAIN=sharegpt PATTERNS=sharegpt_1h   bash hpc/run_study.sh hour
  ```
- [ ] Watch with this command; it also releases held jobs:
  ```bash
  watch -n 20 'squeue -u $USER -h -t PD -o "%i %r" | grep -i held | cut -d" " -f1 | xargs -r scontrol release 2>&1; squeue -u $USER'
  ```
- [ ] Push the results: `git add results/hpc/hour && git commit -m "Add 1 hour runs" && git push`

### 4. Analysis
- [ ] Update the analysis scripts (`analysis/make_charts.py`, `analysis/relay_data.py`, `analysis/coldstart.py`) to read `results/hpc/c2/`, `results/hpc/azure_code*/` and `results/hpc/hour/`.
  They do not yet know the `c2` label.
- [ ] Regenerate `analysis/summary_table_hpc.csv` and the figures.
- [ ] Compute these figures for every run:
  - completed %, TTFT ≤ 2 s %, p50 and p95 TTFT and latency;
  - GPU-hours, both while ready and while held;
  - time to scale;
  - the cold-start breakdown (Slurm queue wait vs model load).

### 5. Report (due Dec 18; `report/` is still empty)
- [ ] Design:
  - the GCP plan (HPA, KEDA, Service) and its HPC equivalent (`autoscaler.py`, routers, Slurm);
  - why HPC (L4 quota denied).
- [ ] Strategies A, B, C, and the C2 router as our extension (central queue and scoring).
- [ ] Results tables and charts: ShareGPT, Azure conv, Azure code, C1 vs C2, 1-hour runs if done.
- [ ] Caveats to state:
  - **Overload:** at max 3 replicas the Azure traces overload the system; TTFT ≤ 2 s is near 0% for every strategy, so compare completed requests and latency.
  - **One repeat:** each run was done once, so results are a first signal, not statistically solid.
  - **B scales slowly:** it adds one replica per check, because pending jobs count toward its limit.
  - **Hidden demand:** the client opens at most 512 connections, so demand beyond that is not visible as waiting requests.
  - **C flaps:** it scaled down soon after scaling up (Azure code max-7 runs).
  - **GPU queue luck:** Burst's queue wait (90–600 s) changes when replicas become ready. For example, C2's third replica on Azure conv was ready 90 s earlier than C1's.
  - **Azure code max-3 set:** it is not useful for comparing strategies; it used the old router and had GPU queue waits of about 600 s.
- [ ] Reuse figures and diagrams from the Dec 10 slides where they still fit.

### 6. Docs clean-up
- [ ] Update `CLAUDE.md` and `README.md`: model is Qwen2.5-7B (not 1.5B); strategies A, B, C, plus C1/C2; how to run the `c2` and `hour` studies.
- [ ] Remove or update the old `TODO.md`.

### 7. Optional
- [ ] Report the Burst job holds to NYU HPC support (hpc@nyu.edu). Jobs 81914, 82250 and 82418 (Dec 17) were held with
  `user env retrieval failed requeued held` on both GPU and CPU partitions.
  Our scripts now release or replace held replicas themselves (`JOB_HELD_RELEASED` and `JOB_HELD_REPLACED` in `events.json`), but a held control job still needs the watch command above.
- [ ] Do not use the Azure code C results on `fix/hpc-autoscaler-lifecycle`. They adopted 3–4 old replicas from a stale registry, so they are invalid.

## Not doing
- No C1 reruns. C1 is the original C run.
- No changes to the A, B or C scaling rules.

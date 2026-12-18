# File index

Every file, 2 to 3 lines each. Claude Code keeps this updated.

- `CLAUDE.md`: project rules for Claude Code. Scope, layout, experiment spec, conventions, safety rules.
- `README.md`: overview and where to start.
- `TODO_REMAINING.md`: what is left before the Dec 18 deadline (merge, 1 hour runs, analysis, report), with the commands to run; replaces the older `TODO.md`.
- `config/relay.env.example`: every setting for GCP and Torch. Copy to `config/relay.env`, which is never committed.
- `k8s/vllm.yaml`: vLLM Deployment and Service on L4 GPU nodes. A template filled with envsubst.
- `k8s/vllm-servicemonitor.yaml`: tells Prometheus to scrape vLLM metrics every 15 s.
- `k8s/strategy-a-hpa.yaml`: Strategy A, HPA on CPU use.
- `k8s/strategy-b-keda.yaml`: Strategy B, KEDA on waiting requests per replica.
- `k8s/loadgen.yaml`: Locust pod inside the cluster; runs start with kubectl exec.
- `hpc/vllm_replica.sbatch`: one vLLM replica as a Torch GPU job; registers host and port in its run's registry folder (`REGISTRY`, set by `control.sbatch`) for the router.
- `hpc/download_model.sh`: one time pull of the vLLM SIF and model weights into /scratch.
- `hpc/relay_env.sh`: sourced by every HPC script. Loads `config/relay.env` and exports it so the Python autoscaler, router and replay see the settings; a setting given on the command line (for example `MAX_REPLICAS=10`) wins. Decides each strategy's router (`relay_router_for`: a, b, c, c1 round robin; c2 the central queue) and names each run's results folder (`relay_run_dir`). `relay_control_time` and `relay_replica_time` give the longer Slurm time limits of 2 hour runs (empty otherwise).
- `hpc/control.sbatch`: one run on the CPU partition: its own registry folder and replica job name (so chains can overlap), the router, the baseline replica, the autoscaler and the load generator (720 s or 1 hour traces); writes `meta.json` with every setting. c1 and c2 are Strategy C, unchanged, with round robin or the central queue router. If Burst holds the baseline replica (a GPU node that fails while booting), releases it, or cancels and resubmits it.
- `hpc/autoscaler.py`: the HPC autoscaler, one check every 15 s: reads vLLM metrics and the C2 router's queue, applies Strategy A, B or C, submits or cancels replica jobs, and writes `timeseries.csv` and `events.json`. A replica that Burst holds is released once (`JOB_HELD_RELEASED`); if refused or held again it is cancelled and resubmitted (`JOB_HELD_REPLACED`), so it never blocks scale ups.
- `hpc/router_selftest.sh`: checks the routers on a CPU node with fake vLLM servers, no GPU, about 90 s: for rr, jsq and score, replicas found, 20 requests answered, abandoned requests dropped; for the C2 router, requests wait in arrival order when replicas are full, a waiting request whose client leaves is removed, a new replica wins, KV use is read.
- `hpc/router.py`: round robin router used by a, b, c and c1 (as in the original runs); health checks the registry every 5 s; cancels a request on vLLM when its client gives up (`ROUTER_CANCEL_ON_DISCONNECT`).
- `hpc/router_jsq.py`: the C2 router: one central first-come-first-served queue; the oldest request goes to the replica with the lowest score (requests in flight, KV cache use, a fading bonus for new replicas). Waits only when every replica has `C2_SLOTS` in flight; reports `queued`, which the autoscaler adds to waiting. `--policy jsq` is plain fewest-in-flight.
- `hpc/run_study.sh`: submits a whole study as a chain of control jobs that run one at a time (`--dependency=singleton` on `relay-ctrl-<CHAIN>`; different `CHAIN`s run side by side). Studies include `c2` (c2 on sharegpt and azure_conv) and `hour` (a, b, c1, c2 on the three 1 hour traces). Checks each trace first; skips runs that already have results. The `hour` study pins MAX_REPLICAS=10, COLD_START_S=300, SCALE_DOWN_WINDOW_S=120, ROUTER_CANCEL_ON_DISCONNECT=1 (the settings of the 1 hour ShareGPT runs) and warns if one is changed; `STRATEGIES` picks strategies; 2 hour traces get a 3:30 control time limit.
- `docs/RUN_ON_GCP.md`: GCP run guide from zero to teardown. GCP was tried, not used for results; see the note at its top.
- `docs/VERIFY.md`: step by step verification. Part 1 (free local checks) applies to shared code; parts 2 and 3 are GCP only.

## datasets/
- `datasets/prepare_sharegpt.py`: downloads the raw ShareGPT v3 file to `datasets/raw/` (git ignored), checks its SHA-256, and writes the first user prompt and first reply length of each conversation, in Qwen2.5 tokens, with vLLM's benchmark filters.
- `datasets/prepare_azure.py`: makes a replay file from the Azure LLM Inference Trace 2024: one window (default May 15, 2024), squeezed in time, randomly thinned to a target rate, each prompt built from ShareGPT text to the exact trace length. Writes a `.jsonl.gz` and a `.json` with every setting and statistic.
- `datasets/azure/azure_{conv,code}_20240515_24h_in_720s_20rps.jsonl.gz` and `.json`: the two prepared replay files, about 14,400 requests each over 720 s. Made by the script above; rebuild with a new `--mean-rps` after calibration.
- `datasets/raw_parts/`: the three full raw downloads (Azure conversation and coding traces, ShareGPT v3), gzip compressed and split into pieces of at most 95 MiB because GitHub refuses files over 100 MB. `SHA256SUMS` holds the checksum of each original file.
- `datasets/join_raw.sh`: joins and unzips the pieces in `datasets/raw_parts/` into `datasets/raw/` and checks every file against `SHA256SUMS`. Skips files that are already there and correct.
- `datasets/sharegpt/sharegpt_v3_first_turns.jsonl.gz`: the prepared ShareGPT file, 52,129 real prompts with `prompt_tokens` and `output_tokens`. Made by the script above; do not edit by hand.

## Analysis (shared by both platforms)
- `analysis/relay_data.py`: loads run folders (`results/<platform>/<study>/<run>/` with `meta.json`) and computes per run metrics: SLO violation rate, p50 and p95 TTFT and latency, GPU hours, time to scale. Its docstring defines every metric.
- `analysis/coldstart.py --platform hpc`: splits every scale up into decision, queue wait (node start), model load and other. Reads `events.json` in the format its docstring gives.
- `analysis/make_charts.py --platform hpc`: writes slide ready PNGs to `analysis/figures/` plus summary tables. Skips charts whose study has no runs.
- `analysis/relay_analysis.ipynb`: notebook view of the same tables and charts; set `PLATFORM` in the first cell.
- `analysis/make_synthetic.py`: writes FAKE runs to `results/synthetic/` (git ignored) to test the analysis before real runs. Never report these numbers.

## Load test helpers and local checks
- `loadtest/replay_azure.py`: async replay driver: sends Azure 2024 (`datasets/azure/*.jsonl.gz`) or ShareGPT requests at their scheduled times to `/v1/completions` and writes `requests.csv`. Traces of 720 s, 1 hour (`*_1h`) and 2 hours (`azure_*_2h`: two days squeezed 24 times, like the 1 hour runs); stops first if any prompt + answer exceeds `MAX_MODEL_LEN`; `--check-only` runs just that check.
- `loadtest/mock_server.py`: standard library fake vLLM with streaming chat and completions, `/health` and `/metrics` (waiting, running, a stand-in KV cache use); `--max-seqs` makes `vllm:num_requests_waiting` rise under load.
- `loadtest/smoke_test.py`: sends one streaming chat request and prints the answer, TTFT and latency.
- `scripts/check_local.sh`: every check that needs no cloud or GPU: script syntax, Python compile, manifest rendering, mock server load test, synthetic analysis.

## GCP (tried, not used for results)
- `k8s/*.yaml`: vLLM Deployment and Service, ServiceMonitor, Strategy A HPA, Strategy B KEDA ScaledObject, Locust pod. Templates filled with envsubst.
- `monitoring/kps-values.yaml`, `monitoring/relay-dashboard.json`: Prometheus stack settings and the Grafana dashboard.
- `scripts/gcp/`: cluster create and teardown, GPU proof, image copy, monitoring install, serving deploy, metrics check, calibration, strategy switch, one run (`run_experiment.sh`), whole study (`run_study.sh`), metrics export, scale to zero. Every script has `--help`.
- `docs/RUN_ON_NYU_HPC.md`: Complete NYU HPC Burst (OOD / Slurm) runbook, setup, smoke test, and study execution.
- `docs/PROMPTS_STEP_BY_STEP.md`: Claude Code prompts, one per build step.
- `docs/PROMPT_ALL_AT_ONCE.md`: one Claude Code prompt that builds everything.

## Report
- `report/report_fixes.tex`: LaTeX replacement text for each section of the draft report (abstract, task table, related work with references, exact strategy rules, metric definitions, result tables recomputed from `results/hpc/`, oscillation finding, limitations, conclusion). Paste each block over the matching section; needs `booktabs`, `tabularx`, `amsmath`, `url`. `%` comments mark rows still waiting on runs (A 1 hour, Azure conv 1 and 2 hour).

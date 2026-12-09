# File index

Every file, 2 to 3 lines each. Claude Code keeps this updated.

- `CLAUDE.md`: project rules for Claude Code. Scope, layout, experiment spec, conventions, safety rules.
- `README.md`: overview and where to start.
- `config/relay.env.example`: every setting for GCP and Torch. Copy to `config/relay.env`, which is never committed.
- `k8s/vllm.yaml`: vLLM Deployment and Service on L4 GPU nodes. A template filled with envsubst.
- `k8s/vllm-servicemonitor.yaml`: tells Prometheus to scrape vLLM metrics every 15 s.
- `k8s/strategy-a-hpa.yaml`: Strategy A, HPA on CPU use.
- `k8s/strategy-b-keda.yaml`: Strategy B, KEDA on waiting requests per replica.
- `k8s/loadgen.yaml`: Locust pod inside the cluster; runs start with kubectl exec.
- `hpc/vllm_replica.sbatch`: one vLLM replica as a Burst GPU job on one A100 (`c12m85-a100-1`); registers host and port for the router. `REPLICA_REGISTRY` makes it register in the warm pool folder instead (used by `hpc/pool.py`). The tensor parallel size follows the number of GPUs Slurm gives the job.
- `hpc/router.py`: the single address Locust or the replay sends to. Reads the replica registry every 5 s, keeps replicas that pass /health, and forwards streaming requests. `--routing rr` (round robin, default) or `--routing jsq` (join the shortest queue: the replica with the fewest requests in flight from the router). `GET /router/status` shows the mode and requests in flight per replica.
- `hpc/pool.py`: warm GPU pool. `serve` keeps POOL_SIZE single A100 replica jobs (named `relay-pool`), sends filler requests from `loadtest/prompts.json` to each one not in use, starts a study with `POOL=1` once all are healthy, and releases every replica when the study's control jobs are gone. `take` moves one free replica into the router registry. Pool timings go to `results/hpc/pool/pool_<job id>.json`.
- `hpc/pool.sbatch`: the CPU job that runs `hpc/pool.py serve` for up to 24 h (`sbatch hpc/pool.sbatch jsq`). Its exit trap cancels the pool replicas, so no GPU is left running if it ends early.
- `hpc/control.sbatch`: one experiment run on a CPU node: router, first replica, autoscaler, load generator, `meta.json`. `ROUTING=jsq` in the environment selects the router mode and adds `_jsq` to the run folder. With `POOL=1` (set by `hpc/pool.sbatch`) the first replica comes from the warm pool, and the run hands its replicas back at the end; `meta.json` records `"pool": true`.
- `hpc/run_study.sh`: runs every run of a study one after another and skips runs that already have `requests.csv`. Study `jsq` runs Strategy C with round robin and with JSQ on ShareGPT and both Azure traces. With `CHAIN=1` it submits every run at once as a Slurm chain (`--dependency=singleton`) and exits, so no idle process waits on the cluster.
- `hpc/download_model.sh`: one time pull of the vLLM SIF and model weights into /scratch.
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
- `loadtest/replay_azure.py`: async replay driver that sends prepared Azure 2024 trace requests (`datasets/azure/*.jsonl.gz`) at their scheduled `offset_s` to `/v1/completions` and writes `requests.csv`.
- `loadtest/mock_server.py`: standard library fake vLLM with streaming, `/health` and `/metrics`; `--max-seqs` makes `vllm:num_requests_waiting` rise under load.
- `loadtest/smoke_test.py`: sends one streaming chat request and prints the answer, TTFT and latency.
- `scripts/check_local.sh`: every check that needs no cloud or GPU: script syntax, Python compile, manifest rendering, mock server load test, synthetic analysis.

## GCP (tried, not used for results)
- `k8s/*.yaml`: vLLM Deployment and Service, ServiceMonitor, Strategy A HPA, Strategy B KEDA ScaledObject, Locust pod. Templates filled with envsubst.
- `monitoring/kps-values.yaml`, `monitoring/relay-dashboard.json`: Prometheus stack settings and the Grafana dashboard.
- `scripts/gcp/`: cluster create and teardown, GPU proof, image copy, monitoring install, serving deploy, metrics check, calibration, strategy switch, one run (`run_experiment.sh`), whole study (`run_study.sh`), metrics export, scale to zero. Every script has `--help`.
- `docs/RUN_ON_NYU_HPC.md`: Complete NYU HPC Burst (OOD / Slurm) runbook, setup, smoke test, and study execution.
- `docs/PROMPTS_STEP_BY_STEP.md`: Claude Code prompts, one per build step.
- `docs/PROMPT_ALL_AT_ONCE.md`: one Claude Code prompt that builds everything.

# File index

Every file in the repo, 2 to 3 lines each, so anyone on the team can explain any of them.

## Top level
- `README.md`: what Relay is, the main results, setup on NYU HPC Burst, how to run and reproduce every experiment, and how to recompute the results.
- `requirements.txt`: Python packages, grouped by use (experiments, dataset preparation, analysis, Locust). vLLM itself runs inside the pinned container image.
- `config/relay.env.example`: every setting, each with a comment. Copy it to `config/relay.env` and set your NetID; `config/relay.env` is never committed.
- `.gitignore`: keeps secrets, `config/relay.env`, job logs, raw downloads, the one-hour Azure replay files (over 100 MB) and container images out of git.

## hpc/ (NYU HPC Burst: every reported result)
- `hpc/control.sbatch`: one run on the CPU partition. It gives the run its own registry folder and replica job name, so chains can overlap. It starts the router, the baseline replica, the autoscaler and the trace replay, writes `meta.json` with every setting, and cancels the run's replicas at the end. If Burst holds the baseline replica, it releases it, or cancels and resubmits it.
- `hpc/control_gpu.sbatch`: same arguments as `control.sbatch`, but runs on an A100 node with the baseline vLLM replica next to the control processes. Used for the one-hour Azure runs and the one-hour ShareGPT A run, after system cancellations of long CPU-partition jobs.
- `hpc/vllm_replica.sbatch`: one vLLM replica as a one-A100 job (Apptainer). Writes `host:port` into the run's registry folder (`REGISTRY`, set by the control job) and removes it on exit; each replica has its own Outlines cache in `/tmp`.
- `hpc/autoscaler.py`: one check every 15 s. It reads vLLM metrics and the C2 router's queue, applies Strategy A (HPA rule), B (KEDA rule) or C (TAP-Scale), submits or cancels replica jobs, and writes `timeseries.csv` and `events.json`. Held replica jobs are released once (`JOB_HELD_RELEASED`), otherwise replaced (`JOB_HELD_REPLACED`).
- `hpc/router.py`: round-robin router used by A, B, C and C1. Health-checks the registry every 5 s and cancels a request on vLLM when its client gives up (`ROUTER_CANCEL_ON_DISCONNECT`).
- `hpc/router_jsq.py`: the C2 router. One central first-come-first-served queue; the oldest request goes to the replica with the lowest score (requests in flight, KV-cache use, a fading bonus for new replicas). Requests wait in it only when every replica has `C2_SLOTS` in flight. `--policy jsq` gives plain fewest-in-flight routing.
- `hpc/relay_env.sh`: sourced by every HPC script. Loads `config/relay.env`; a setting given on the command line wins. Picks each strategy's router (`relay_router_for`) and names each run's results folder (`relay_run_dir`; `RESULTS_STUDY` replaces the study name).
- `hpc/run_study.sh`: submits a whole study as a chain of control jobs that run one at a time (`--dependency=singleton` on `relay-ctrl-<CHAIN>`). Checks every trace first and skips runs that already have results. The `hour` study pins the settings of the one-hour runs and warns if one is changed.
- `hpc/download_model.sh`: one-time pull of the vLLM container image (as a SIF) and the Qwen2.5-7B-Instruct weights into `/scratch`.
- `hpc/router_selftest.sh`: tests both routers on a CPU node with fake vLLM servers, no GPU, about 2 minutes. Prints PASS or FAIL per check.
- `hpc/run_ab_once.sh`: early helper that ran Strategy A and B once on the synthetic spike shape (results in `results/hpc/main/`).

## loadtest/
- `loadtest/replay_azure.py`: async replay client used for all results. Sends Azure (`datasets/azure/*.jsonl.gz`) or ShareGPT requests at their scheduled times to `/v1/completions` and writes `requests.csv`. Handles 720 s, 1-hour and 2-hour traces; `--check-only` only checks that the trace exists and fits `MAX_MODEL_LEN`.
- `loadtest/locustfile.py`: synthetic Locust traffic shapes (steady, ramp, spike), used by the early runs and by `scripts/check_local.sh`.
- `loadtest/prompts.json`: fixed prompts for the Locust shapes.
- `loadtest/mock_server.py`: standard-library fake vLLM with streaming completions, `/health` and `/metrics`, for tests without a GPU.
- `loadtest/smoke_test.py`: sends one streaming request and prints the answer, TTFT and latency.

## datasets/
- `datasets/prepare_azure.py`: makes a replay file from the Azure LLM Inference Trace 2024. Takes one window (default May 15, 2024), squeezes it in time, randomly thins it to a target rate, and builds each prompt from ShareGPT text to the exact trace length. Writes a `.jsonl.gz` and a `.json` with every setting and statistic.
- `datasets/prepare_sharegpt.py`: from the raw ShareGPT V3 file, keeps the first user prompt and first reply length of each conversation, in Qwen2.5 tokens, with vLLM's benchmark filters.
- `datasets/azure/azure_{conv,code}_20240515_24h_in_720s_20rps.jsonl.gz` and `.json`: the two 720 s replay files, about 14,400 requests each. The one-hour files are rebuilt with `--duration-s 3600` (README, Section 10).
- `datasets/sharegpt/sharegpt_v3_first_turns.jsonl.gz`: 52,129 prepared ShareGPT prompts with `prompt_tokens` and `output_tokens`.
- `datasets/raw_parts/`: the three raw downloads (Azure conversation and code traces, ShareGPT V3), gzip compressed and split into pieces under GitHub's 100 MB limit; `SHA256SUMS` holds each original file's checksum.
- `datasets/join_raw.sh`: joins and unzips the pieces into `datasets/raw/` (git-ignored) and checks them against `SHA256SUMS`.

## analysis/
- `analysis/report_metrics.py`: recomputes every number in the report from `results/hpc/`, standard library only. Covers completion, SLO attainment, TTFT and latency percentiles, ready and allocated GPU-hours, peak queues and scale actions, plus the cold-start breakdown. Writes `results/hpc/report_metrics.csv`.
- `analysis/relay_data.py`: loads run folders and computes per-run metrics for the charts; its docstring defines each metric.
- `analysis/coldstart.py --platform hpc`: splits every scale-up into decision, Slurm queue, model load and other; writes `results/hpc/coldstart.csv`.
- `analysis/make_charts.py --platform hpc`: PNG charts in `analysis/figures/` and summary tables (`analysis/summary_table_hpc.csv`). The report's own charts are drawn inside `report/main.tex`.
- `analysis/relay_analysis.ipynb`: notebook view of the same tables and charts.
- `analysis/make_synthetic.py`: writes FAKE runs to `results/synthetic/` (git-ignored) to test the analysis code. Never report these numbers.
- `analysis/live_demo.html`: browser replay of the recorded runs of every experiment (E1 to E8): GPUs becoming ready, queues and completions, side by side, at 1 to 60 times real speed. Deployed from https://github.com/manavparikh2203/relay-live-demo. Hosted at https://relay-live-demo.vercel.app/analysis/live_demo.html.

## results/hpc/
- One folder per run: `<study>/<strategy>_<pattern>_r<repeat>[_variant]/` with `meta.json`, `requests.csv`, `timeseries.csv` and `events.json` (README, Section 8). 36 runs with all four files, plus two early Locust runs in `main/`.
- `results/hpc/report_metrics.csv`: one row per run, written by `analysis/report_metrics.py`.
- `results/hpc/coldstart.csv`: one row per scale-up, written by `analysis/coldstart.py`.

## report/
- `report/Relay_Report.pdf`: the final report as a PDF, compiled from `main.tex` in Overleaf.
- `report/main.tex`: the final report as one self-contained LaTeX file (compiles in Overleaf, no image files). Covers the platform choice, the HPA/KEDA-to-Slurm mapping, design, datasets, experiment map, metric definitions with denominators, all eight experiments and the code package appendix. Every number comes from `analysis/report_metrics.py`.

## presentation/
- `presentation/Relay_Presentation.pdf`: the final presentation slides (25 slides).

## scripts/ and docs/
- `scripts/check_local.sh`: every check that needs no cloud account or GPU: script syntax, Python compile, manifest rendering, secrets not tracked, mock-server load test and synthetic analysis.
- `docs/FILES.md`: this file.

## GCP design (tried, not used for results)
- `k8s/*.yaml`: vLLM Deployment and Service, ServiceMonitor, Strategy A HPA, Strategy B KEDA ScaledObject, Locust pod. Templates filled with envsubst.
- `monitoring/kps-values.yaml`, `monitoring/relay-dashboard.json`: Prometheus stack settings and the Grafana dashboard.
- `scripts/gcp/`: cluster create and teardown, GPU proof, image copy, monitoring install, serving deploy, metrics check, calibration, strategy switch, one run, whole study, metrics export, scale to zero. Every script has `--help`.
- `docs/RUN_ON_GCP.md`: the GKE run guide; the note at its top explains why it was not used.

## research_direction/ (early prototype, not used for results)
- `research_direction/controller/tap_controller.py`, `baselines.py`: first offline version of the TAP-Scale controller and the A and B baselines.
- `research_direction/simulation/sim_engine.py`, `experiments/`, `results/`: discrete-event simulator and its plots, written before the live controller in `hpc/autoscaler.py`.

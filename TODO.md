# Relay TODO & Remaining Experiments

## 1. HPC Experiments (NYU HPC Burst, `Qwen/Qwen2.5-7B-Instruct`)
- [x] **ShareGPT v3 3-Strategy Comparison (`a`, `b`, `c`):** Completed (`a_sharegpt_r1`, `b_sharegpt_r1`, `c_sharegpt_r1`).
- [ ] **Azure 2024 Traces (`azure_conv` & `azure_code` × `a`, `b`, `c`):**
  ```bash
  nohup bash hpc/run_study.sh azure > logs/study_azure.log 2>&1 &
  ```
- [ ] **Tune `COLD_START_S` for 7B (`90s–120s`):** Test Strategy C with `COLD_START_S=90` to match actual 7B Slurm + weight-load cold start.
- [ ] **Queue Threshold Sweep (`{2, 5, 10, 50}`):**
  ```bash
  sbatch --export=ALL hpc/control.sbatch sweep b sharegpt 1 <threshold>
  ```

## 2. Router & Sensitivity Extensions
- [x] **Queue-Aware Routing code (`--routing jsq`):** `hpc/router.py` sends each request to the healthy replica with the fewest requests in flight; `ROUTING=jsq` selects it in `control.sbatch` and `run_study.sh`.
- [ ] **Queue-Aware Routing runs (Strategy C, round robin vs JSQ, ShareGPT + both Azure traces):**
  ```bash
  nohup bash hpc/run_study.sh jsq > logs/study_jsq.log 2>&1 &
  ```
- [ ] **SLO TTFT Sensitivity Study (`{1s, 2s, 5s, 10s, 30s, 60s, 120s}`):** Post-process `requests.csv` across runs (no extra GPU hours needed).

## 3. Analysis, Presentation (Dec 10), & Report (Dec 18)
- [ ] **Cold-Start Breakdown:** Run `python3 analysis/coldstart.py --platform hpc`.
- [ ] **Generate Charts:** Run `python3 analysis/make_charts.py --platform hpc`.
- [ ] **Report & Slides:** Include block diagram mapping K8s HPA/KEDA/Service to Slurm `autoscaler.py`/`router.py`, reason for Slurm (GCP GPU quota denials), and 5 core metrics (SLO violation rate, p50/p95 TTFT & latency, failure rate, time to scale, GPU-hours).

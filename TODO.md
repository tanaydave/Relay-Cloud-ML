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
- [ ] **Queue-Aware Routing (`Join-Shortest-Queue` / `--routing jsq`):** Update `hpc/router.py` to route new requests to the healthy replica with the fewest active/waiting requests instead of round-robin.
- [x] **SLO TTFT Sensitivity Study (`{2s, 5s, 10s, 20s, 30s, 60s, 120s}`):** Computed from ShareGPT `requests.csv` (`A: 7.2%→15.4%`, `B: 5.1%→17.9%`, `C: 5.0%→25.5%`).

## 3. Analysis, Presentation (Dec 10), & Report (Dec 18)
- [x] **Cold-Start Breakdown:** Run `python3 analysis/coldstart.py --platform hpc` (`results/hpc/coldstart.csv`: ~105–135s Slurm queue/boot + ~151–196s 7B model load).
- [x] **Generate Charts:** Generated `analysis/summary_table_hpc.csv` and `analysis/figures/sharegpt_abc_summary.png`.
- [ ] **Report & Slides:** Include block diagram mapping K8s HPA/KEDA/Service to Slurm `autoscaler.py`/`router.py`, reason for Slurm (GCP GPU quota denials), and 5 core metrics (SLO violation rate, p50/p95 TTFT & latency, failure rate, time to scale, GPU-hours).

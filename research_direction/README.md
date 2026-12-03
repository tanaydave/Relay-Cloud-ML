# TAP-Scale: Token-Aware Predictive Autoscaling for Large Language Model Serving

This research project evaluates domain-aware, predictive cloud autoscaling for Large Language Model (LLM) inference against state-of-the-art cloud baselines (Kubernetes HPA, KEDA, and RPS thresholding).

Target Venue: **MLSys / ACM SoCC / IEEE Cloud**

---

## 1. Project Directory Structure

```text
research_direction/
├── README.md                  # This research project charter & roadmap
├── datasets/                  # Trace datasets & loaders (Azure LLM, ShareGPT)
│   ├── download_traces.py     # Script to pull & sample Azure SOSP '24 & ShareGPT traces
│   └── traces_schema.md       # Formal documentation of the timestamped schema
├── simulation/                # Trace-driven Discrete Event Simulator (for cluster scale-out)
│   ├── sim_engine.py          # Discrete-event queue & KV-cache allocation simulator
│   └── empirical_profiles.json# Calibration constants profiled from real NYU HPC A100 runs
├── controller/                # Production TAP-Scale Controller algorithms
│   ├── tap_controller.py      # Core token-aware & lead-velocity predictive engine
│   └── baselines.py           # Algorithmic implementations of HPA, KEDA, and RPS
├── experiments/               # Reproducible experiment runner scripts
│   ├── run_trace_eval.py      # End-to-end trace replay against physical or simulated replicas
│   └── evaluate_metrics.py    # Compute TTFT CDFs, SLO violation rates, and GPU-hour metrics
└── results/                   # Evaluation results, logs, and publication-ready figures
    └── figures/               # Output vector charts (TTFT CDF, scaling timelines, goodput)
```

---

## 2. Theoretical Formulation

### A. The KV-Cache Saturation Index ($\Omega$)
Unlike web requests, an LLM query reserves memory proportionally to prompt and generation length. For an active instance with $B_{\text{total}}$ PagedAttention blocks (each storing 16 tokens):
$$\Omega(t) = \frac{\sum_{i \in \text{in-flight}} \lceil (\text{prompt}_i + \text{generated}_i) / 16 \rceil}{B_{\text{total}}}$$

### B. Lead-Velocity Predictive Scale-Out
Given a physical cloud/Slurm provisioning latency $T_{\text{cold}}$ (e.g. 60–90 seconds):
$$V(t) = \alpha \cdot \frac{\Delta \Omega}{\Delta t} + (1 - \alpha) \cdot V(t - 1)$$
$$\hat{\Omega}(t + T_{\text{cold}}) = \Omega(t) + V(t) \cdot T_{\text{cold}}$$

Scale-out is triggered **$T_{\text{cold}}$ seconds before** queue exhaustion occurs.

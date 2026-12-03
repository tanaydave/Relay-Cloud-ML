# TAP-Scale: Token-Aware Predictive Autoscaling for LLM Serving

**TAP-Scale** is the research extension of the Relay project. It investigates why traditional cloud autoscalers (**Kubernetes HPA**, **CNCF KEDA**, **Target-RPS**) fail under generative LLM workloads, and introduces a white-box, **Token-Aware Predictive** control plane that bridges internal **vLLM PagedAttention** memory dynamics with real cloud GPU provisioning delays ($T_{\text{cold}} \approx 60\text{–}90\text{s}$).

- **Target Venues:** MLSys / ACM SoCC / IEEE Cloud / EuroSys Workshop
- **Related Docs:** [`docs/RESEARCH_AUTOSCALING_PROPOSAL.md`](../docs/RESEARCH_AUTOSCALING_PROPOSAL.md) · [`docs/RESEARCH_PERSPECTIVE.md`](../docs/RESEARCH_PERSPECTIVE.md) · [`docs/TOP_CONFERENCE_PAPERS.md`](../docs/TOP_CONFERENCE_PAPERS.md)

---

## 1. What We Are Doing & Why

### What We Are Doing
We are designing, simulating, and evaluating **TAP-Scale**, a **domain-aware, predictive cluster autoscaler** for generative LLM serving (vLLM). Instead of scaling on generic web-microservice signals, TAP-Scale reads internal KV-cache memory pressure and token arrival velocity to scale GPU replicas ahead of traffic surges, and benchmarks this against industry baselines (**Kubernetes HPA**, **CNCF KEDA**, **Target-RPS**) using real timestamped production trace distributions.

### Why We Are Doing It
Standard cloud autoscalers break down on LLM workloads due to three structural blind spots:
1. **The Utilization Paradox (Why HPA Fails):** Host CPU stays low (20–35%) while GPU VRAM (PagedAttention KV-cache) saturates and drops requests. CPU-based scaling reacts far too late.
2. **Token-Length Asymmetry (Why KEDA & RPS Fail):** Counting raw waiting requests ($N=5$) or RPS treats a 10-token chat message identically to a 2,000-token summarization job, causing either under-provisioning (drop storms) or wasted GPU-hours.
3. **The 60–90s Provisioning Gap (Cold-Start Trap):** Booting a cloud GPU VM, initializing CUDA, and loading model weights takes **60–90 seconds**. Reactive autoscalers trigger *after* the queue backs up, leaving users stuck in 503 cascades during the boot window.

---

## 2. What Is Our Novelty

While prior systems optimize *inside* a static GPU pool or scale clusters using *black-box* web heuristics, **TAP-Scale** introduces three concrete contributions:
1. **White-Box KV-Cache Saturation Ledger ($\Omega$):** Tracks real-time PagedAttention block consumption (prompt + expected decode tokens) rather than integer request counts or CPU%.
2. **Lead-Velocity Cold-Start Projection ($\hat{\Omega}(t + T_{\text{cold}})$):** Uses an EWMA derivative of token demand ($\frac{d\Omega}{dt}$) projected forward by the physical GPU boot time $T_{\text{cold}}$ to trigger scale-out *before* queue exhaustion occurs.
3. **Provisioning-Gap Awareness:** Bridges ML runtime telemetry (vLLM) with cluster-level orchestration (Kubernetes / Slurm), enabling graceful degradation or warm-spare multiplexing while new GPU nodes are booting.

---

## 3. Past Studies We Build On & How We Compare

Our work sits at the intersection of **intra-node LLM serving engines**, **static phase-disaggregation systems**, and **cloud elasticity controllers**:

| Past Study / System | Venue / Origin | What It Solved | Gap / Contrast with TAP-Scale |
| :--- | :--- | :--- | :--- |
| **vLLM (PagedAttention)** | SOSP 2023 (UC Berkeley) | Eliminated KV-cache VRAM fragmentation *within a single GPU* via OS-style paging. | Single-node/fixed-group engine; **no cluster autoscaling**. We use vLLM as our serving runtime and read its KV-block telemetry. |
| **Orca** | OSDI 2022 (SNU / MSRA) | Iteration-level continuous batching to boost GPU throughput. | Assumes a **statically provisioned** GPU cluster; zero elasticity. |
| **FastServe** | OSDI 2023 (PKU / MSRA) | Preemptive MLFQ token scheduling to prevent head-of-line blocking. | Optimizes request ordering on **existing GPUs**; does not provision or release nodes. |
| **DistServe** | OSDI 2024 (PKU / MSRA) | Disaggregates compute-bound **Prefill** and memory-bound **Decode** onto separate GPUs. | Operates on a **fixed cluster topology**; orthogonal to dynamic burst elasticity. |
| **Splitwise** | ASPLOS 2024 (Microsoft / UW) | Hardware-heterogeneous phase splitting between prefill and decode nodes. | Static capacity co-design; does not handle time-varying traffic surges or cold starts. |
| **DynamoLLM** | 2024 (UIUC / Microsoft) | Dynamic cluster reconfiguration (DVFS, parallelism) for energy/carbon efficiency; published **Azure Code & Conv traces**. | Assumes GPUs are **already powered on**; we adopt their Azure trace methodology to solve **horizontal cold-start scaling**. |
| **Shepherd** | NSDI 2023 (UC Berkeley) | Cloud elasticity & spot/on-demand scaling for traditional DNNs with SLO guarantees. | Pre-dates autoregressive LLMs; no KV-cache memory growth or token-length asymmetry. |
| **Serverless in the Wild** | ASPLOS 2020 (Microsoft / Princeton) | Characterized production cloud burstiness and proposed histogram-based pre-warming. | Focused on stateless serverless functions; inspires our predictive cold-start mitigation for stateful GPU instances. |
| **HPA / KEDA / UbiOps** | CNCF / Commercial MLOps | Industry-standard CPU, integer-queue, or historical-boot-time autoscaling. | Black-box to token lengths and GPU KV-cache memory; TAP-Scale replaces these heuristics with white-box token-aware prediction. |

---

## 4. Directory Structure

```text
research_direction/
├── README.md                          # This guide: architecture, datasets, runs, and roadmap
├── controller/
│   ├── baselines.py                   # KubernetesHPA, KEDAScaledObject, TargetRPSAutoscaler
│   └── tap_controller.py              # TAPScaleController (KV-block headroom + EWMA lead velocity)
├── datasets/
│   ├── download_traces.py             # Generates timestamped Poisson/burst traces into SQLite & JSON
│   ├── traces.db                      # SQLite database (5,000 timestamped queries, indexed by arrival)
│   ├── azure_trace_sample.json        # First 100 trace entries for quick inspection
│   └── traces_schema.md               # Formal schema & Azure/ShareGPT dataset specifications
├── simulation/
│   └── sim_engine.py                  # Discrete-event cluster simulator (A100 VRAM & cold-start model)
├── experiments/
│   ├── run_trace_eval.py              # Replays traces.db across all 4 controllers (HPA, KEDA, RPS, TAP)
│   └── make_research_plots.py         # Generates publication-ready PNG figures from results JSON
└── results/
    ├── azure_trace_comparison.json    # Saved metrics from the 3,500-query trace evaluation
    └── figures/
        ├── fig1_slo_violation_rate.png
        └── fig2_tradeoff_curve.png
```

---

## 5. Core Architecture & Theory

Traditional autoscalers treat LLM inference like stateless web microservices. **TAP-Scale** models two LLM-specific physical constraints:

1. **Virtual KV-Cache Saturation Index ($\Omega$):**
   In vLLM, VRAM exhaustion happens in PagedAttention blocks (16 tokens/block) before host CPU saturates:
   $$\Omega(t) = \frac{\sum_{i \in \text{in-flight}} \lceil (\text{prompt}_i + \text{output}_i) / 16 \rceil}{N_{\text{replicas}} \cdot B_{\text{per\_replica}}}$$
2. **Lead-Velocity Predictive Scale-Out:**
   Because booting a GPU node on GKE or NYU HPC Burst takes $T_{\text{cold}} \approx 60\text{s}$, reactive scaling triggers too late. TAP-Scale tracks an EWMA derivative of $\Omega(t)$ and projects demand $T_{\text{cold}}$ seconds ahead:
   $$V(t) = \alpha \cdot \frac{\Delta \Omega}{\Delta t} + (1 - \alpha) \cdot V(t - 1), \qquad \hat{\Omega}(t + T_{\text{cold}}) = \Omega(t) + V(t) \cdot T_{\text{cold}}$$
   When $\hat{\Omega}(t + T_{\text{cold}}) > 0.80$, scale-out is triggered **before** the waiting queue overflows.

---

## 6. Datasets & Timestamped Traces

### Currently Included (`datasets/traces.db`)
Generated by `datasets/download_traces.py` following the **Microsoft Azure LLM Inference Trace (SOSP '24 / DynamoLLM)** schema:
- **5,000 timestamped requests** stored in SQLite (`trace_requests` table, indexed on `timestamp_offset_ms`).
- **Poisson + microburst arrival process** with diurnal oscillation.
- **3 realistic task mixes:**
  - `chat_short` (45%): ~120 prompt tokens, ~64 output tokens
  - `coding_medium` (35%): ~600 prompt tokens, ~256 output tokens
  - `doc_summary_long` (20%): ~1,800 prompt tokens, ~512 output tokens

See [`datasets/traces_schema.md`](datasets/traces_schema.md) for the exact SQLite and JSON schema.

### Additional Production Datasets We Can Plug In
For a full conference paper, evaluating across multiple distinct workload distributions prevents overfitting critiques:

| Dataset | Source / Venue | Workload Characteristics | How to Integrate |
| :--- | :--- | :--- | :--- |
| **Azure LLM Inference Traces (`Code` & `Conv`)** | Microsoft (`Azure/AzurePublicDataset`, SOSP '24 / DynamoLLM) | Real microsecond-level production arrival timestamps, prompt tokens, and output tokens (no raw text). | Download CSVs from GitHub, load into `traces.db`, synthesize dummy text of exact token length + `ignore_eos=True`. |
| **ShareGPT v3** | UC Berkeley (vLLM SOSP '23, DistServe OSDI '24) | Real human prompt text and response length distributions (15 to 2,500+ tokens). | Parse JSON conversations into `traces.db` with synthetic Poisson timestamps for real linguistic evaluation. |
| **LMSYS-Chat-1M** | LMSYS (NeurIPS '24) | 1M real multi-turn chat dialogues where KV-cache grows across turns. | Sample multi-turn sessions to test prefix caching & multi-turn memory accumulation. |

---

## 7. Quickstart: How to Run & Reproduce

Run from the repository root (`Relay-Cloud-ML-main/`):

```bash
# 1. Regenerate or resize the timestamped SQLite trace database
python research_direction/datasets/download_traces.py --num-requests 5000 --rps 15.0

# 2. Run the 4-way baseline comparison (HPA vs KEDA vs RPS vs TAP-Scale)
python research_direction/experiments/run_trace_eval.py

# 3. Generate publication-ready charts in research_direction/results/figures/
python research_direction/experiments/make_research_plots.py
```

---

## 8. Current Baseline Evaluation Results (3,500-Query Trace)

Profiled with `sim_engine.py` ($T_{\text{cold}} = 60\text{s}$, A100 throughput = $1200\text{ tok/s}$, $2500$ KV blocks/GPU, $\text{SLO} \le 2.0\text{s}$ TTFT):

| Autoscaler Strategy | SLO Violation Rate | Avg TTFT | P95 TTFT | P99 TTFT | GPU-Hours |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **1. Kubernetes HPA** (`CPU 60%`) | 98.20% | 111.82 s | 226.62 s | 236.61 s | 0.099 |
| **2. Target-RPS** (`25 req/s`) | 92.86% | 41.23 s | 60.18 s | 60.89 s | 0.264 |
| **3. CNCF KEDA** (`Queue T=5`) | 71.91% | 15.60 s | 34.65 s | 37.82 s | 0.252 |
| **4. TAP-Scale (Proposed)** | **69.83%** | **13.81 s** | **31.90 s** | **36.24 s** | 0.380 |

- **Key Observation:** HPA severely under-provisions (0.099 GPU-hrs) because host CPU stays low while VRAM saturates. TAP-Scale achieves the lowest SLO violation rate and lowest P95/P99 tail latency by scaling ahead of cold-start delays.

---

## 9. What All Things We Can Do Next

Here is the concrete menu of experiments and extensions you can build inside `research_direction/`:

1. **Ingest Real `AzurePublicDataset` CSVs & ShareGPT:**
   - Extend `datasets/download_traces.py` to import `AzureLLMInferenceTrace_code.csv`, `AzureLLMInferenceTrace_conv.csv`, and `ShareGPT_V3.json` directly into `traces.db`.
2. **Cold-Start Sensitivity Sweep ($T_{\text{cold}}$ Ablation):**
   - Sweep `t_cold_s` across `{0, 30, 60, 90, 120}` seconds in `run_trace_eval.py` to quantify how TAP-Scale's lead-velocity predictor behaves under different cloud/Slurm provisioning delays.
3. **Add Static Over-Provisioning & UbiOps-Style Baselines:**
   - Add `StaticMax` (always `max_replicas` GPUs, cost upper bound) and a `ModerateColdStart` heuristic (checking `queue * avg_duration > t_cold`) to `controller/baselines.py`.
4. **Provisioning-Gap Load Shedding / Warm-Spare Policy:**
   - Implement an adaptive `max_tokens` clamp or warm-spare tier inside `TAPScaleController` and `sim_engine.py` when nodes are actively booting (`provisioning_nodes > 0`).
5. **Live Replay on NYU HPC Burst (Real A100 Validation):**
   - Connect `TAPScaleController` to `hpc/autoscaler.py` and replay a scaled slice of `traces.db` against live vLLM A100 jobs via `hpc/router.py`, validating simulator predictions against real GPU hardware.
6. **Additional Publication Plots:**
   - Extend `make_research_plots.py` to plot **TTFT CDF curves**, **time-series replica count vs. $\Omega(t)$**, and **SLO vs. $T_{\text{cold}}$** sensitivity lines.

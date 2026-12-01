# Research Proposal: Token-Aware & Elasticity-Conscious LLM Autoscaling

## 1. Executive Summary
Serving Large Language Models (LLMs) in multi-tenant cloud environments introduces a severe mismatch between **workload dynamics** and **cloud infrastructure elasticity**:
1. **Workload Asymmetry:** Memory and compute saturation are driven by **token counts** (prompt lengths + generation lengths) and **KV-cache block exhaustion**, rather than raw HTTP request counts or host CPU cycles.
2. **The Provisioning Delay (Cold Start Gap):** Provisioning a GPU node in modern cloud clusters (Google Cloud GKE, Slurm on NYU HPC) requires **60 to 90 seconds** (VM allocation, driver initialization, container mounting, and weight loading).

Current state-of-the-art serving systems optimize **intra-node batching and scheduling**, while cluster autoscalers use **generic, stateless metrics**. This document defines the exact boundaries of existing work and outlines a novel, publishable autoscaling architecture: **TAP-Scale**.

---

## 2. Taxonomy of Existing Systems vs. Autoscaling Gap

| System / Practice | Venue / Origin | Core Mechanism | Why It Does NOT Solve Cluster Elasticity |
| :--- | :--- | :--- | :--- |
| **vLLM (PagedAttention)** | SOSP 2023 (UC Berkeley) | Eliminates VRAM fragmentation *within a single GPU* using OS-inspired paging for KV cache blocks. | **Single-Node Engine:** Manages memory inside one server; has no cluster-level elasticity or awareness of spinning up/down cloud nodes. |
| **Orca** | OSDI 2022 | Replaces traditional batching with iteration-level continuous scheduling. | **Static Allocation:** Assumes a fixed set of pre-allocated GPUs. Does not scale cluster size dynamically. |
| **AlpaServe / DistServe** | OSDI 2023 / OSDI 2024 | Disaggregates the compute-heavy **Prefill phase** from the memory-bound **Decode phase** across separate GPUs. | **Static Topology:** Operates on fixed GPU pools. Does not address on-demand scaling or cloud provisioning delay. |
| **FastServe** | OSDI 2023 | Implements preemptive multi-level feedback queue (MLFQ) scheduling for token generation. | **Queue Reordering Only:** Solves scheduling priority among waiting requests on existing GPUs; does not provision or release nodes. |
| **Kubernetes HPA** | CNCF Standard | Scales replica count using host resource utilization (e.g. CPU > 60% or GPU duty cycle). | **Memory & Token Blind:** GPU tensor cores saturate while host CPU remains at 25–35%. Scales too late, causing request drops. |
| **KEDA** | CNCF Standard | Scales based on queue length (e.g. `num_requests_waiting > 5`). | **Reactive & Length Blind:** Treats a 10-token prompt identically to a 2,048-token prompt. Triggers *after* queue builds up, failing during the 60–90s cold start gap. |

---

## 3. The Core Research Gap
- **Intra-Node Systems (vLLM, Orca, FastServe, DistServe):** Assume infinite or statically fixed hardware. They excel at squeezing maximum tokens/sec out of an already-running GPU.
- **Cluster Autoscalers (HPA, KEDA, AWS SageMaker):** Manage cluster elasticity, but use primitive, stateless heuristics inherited from traditional microservices.
- **The Intersection Gap:** **There is currently no autoscaler that bridges the internal KV-cache memory dynamics of vLLM with the physical provisioning latency of cloud GPUs.**

---

## 4. The Proposed Architecture: TAP-Scale

### Pillar A: Virtual KV-Cache Block Ledger
Instead of counting HTTP requests ($N$), TAP-Scale monitors available **PagedAttention block slots** across active replicas.
- Computes estimated memory footprint per incoming prompt:
  $$\text{Memory}_{\text{req}} = (\text{Prompt Tokens} + \text{Max Output Tokens}) \times \text{Bytes per Token}$$
- When projected KV block consumption exceeds **80%**, it triggers scale-out *before* the waiting queue forms.

### Pillar B: Velocity-Lead Predictor (Cold-Start Defense)
- Tracks the rate of token arrival derivative ($\frac{d\text{Tokens}}{dt}$) using Exponentially Weighted Moving Average (EWMA).
- Projects demand forward by $T_{\text{cold}} = 60\text{s}$ (the known GPU boot delay).
- Submits allocation jobs (`sbatch` / cloud instance requests) preemptively, ensuring the new GPU is online *at the exact moment* the traffic surge peaks.

### Pillar C: Provisioning Gap Arbitration
During the 60-second window when a new GPU is actively booting:
- Multiplexes low-latency queries to pre-warmed idle buffers.
- Applies adaptive token limits to avoid Out-Of-Memory (OOM) drops until the new instance registers as healthy.

---

## 5. Evaluation Plan & Benchmarks
To evaluate this research paper, the system is benchmarked against **4 baselines**:
1. **HPA Baseline:** CPU/GPU-utilization scaling.
2. **KEDA Baseline:** Raw waiting queue length ($T=5$).
3. **RPS Baseline:** Target request rate scaling (AWS/GCP serverless model).
4. **Static Over-Provisioning:** 3 GPUs active 24/7 (Upper-bound cost baseline).

### Datasets:
- **Microsoft Azure LLM Inference Traces:** Real-world timestamped Poisson arrival traces.
- **ShareGPT Dataset:** Production human prompt and response token length distributions.

### Target Metrics:
- **Time to First Token (TTFT) P95 & P99 Tail Latency**
- **SLO Violation Rate (TTFT > 2.0s)**
- **Total GPU-Hours Consumed (Cost Efficiency)**
- **HTTP 503 / Queue Drop Rate During Cold Start**

# Trace Datasets & Timestamped Database Schema

To ensure academic reproducibility, TAP-Scale benchmarks against production traces published at top systems venues (**SOSP / MLSys**).

---

## 1. Primary Dataset: Microsoft Azure LLM Inference Traces (SOSP 2024)

- **Source:** Microsoft Systems Research & Azure OpenAI Services.
- **Characteristics:** Microsecond-level arrival timestamps from real-world enterprise multi-tenant chat and code generation workloads.
- **Key Physics Captured:** Extreme Poisson burst clustering, multi-tenant arrival jitter, and asymmetric prompt vs. generation token length ratios.

### Canonical Schema (`azure_trace_sample.json` / SQLite DB):

```json
[
  {
    "request_id": "az_000001",
    "timestamp_offset_ms": 0.0,
    "arrival_timestamp": "2024-05-14T09:00:00.000Z",
    "prompt_tokens": 420,
    "max_decode_tokens": 128,
    "actual_output_tokens": 114,
    "task_type": "conversation"
  },
  {
    "request_id": "az_000002",
    "timestamp_offset_ms": 14.2,
    "arrival_timestamp": "2024-05-14T09:00:00.014Z",
    "prompt_tokens": 1850,
    "max_decode_tokens": 512,
    "actual_output_tokens": 482,
    "task_type": "summarization"
  }
]
```

---

## 2. Secondary Dataset: ShareGPT v3 (vLLM Benchmark Suite, SOSP 2023)

- **Source:** UC Berkeley vLLM Evaluation Benchmark.
- **Characteristics:** Real user prompts and assistant outputs from open conversational sessions.
- **Distribution:** High variance in prompt lengths (ranging from 15 tokens to over 2,500 tokens).

---

## 3. Storage & Ingestion

Traces can be ingested in two modes:
1. **In-Memory JSON Stream:** High-speed streaming for discrete-event simulation.
2. **SQLite Database (`traces.db`):** Indexed by `timestamp_offset_ms` for deterministic query replay against physical vLLM clusters.

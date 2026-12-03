# Datasets

Workload datasets for Relay's load tests: the three listed in `research_direction/README.md`.
Raw downloads go to `datasets/raw/`, which git ignores, because GitHub refuses files over 100 MB. What is
committed is a small file made from each raw file by a script in this folder, so anyone can rebuild it.

| Dataset | Real prompt text? | Status | Committed file |
| --- | --- | --- | --- |
| ShareGPT v3 | yes | **downloaded and prepared** | `sharegpt/sharegpt_v3_first_turns.jsonl.gz` (10 MB) |
| Azure LLM Inference Trace 2024 | no, token counts only; prompts built from ShareGPT text | **downloaded and prepared** | `azure/azure_conv_20240515_24h_in_720s_20rps.jsonl.gz` (40 MB), `azure/azure_code_20240515_24h_in_720s_20rps.jsonl.gz` (61 MB) |
| LMSYS-Chat-1M | yes | not downloaded: needs a Hugging Face login and accepting its licence; check that the licence allows putting it on GitHub first | none |

---

## ShareGPT v3

Real conversations that users shared from ChatGPT; vLLM's own serving benchmark uses this file.

| | |
| --- | --- |
| Source | [anon8231489123/ShareGPT_Vicuna_unfiltered](https://huggingface.co/datasets/anon8231489123/ShareGPT_Vicuna_unfiltered), file `ShareGPT_V3_unfiltered_cleaned_split.json` |
| Licence | Apache-2.0, as stated by the Hugging Face repository |
| Raw file | 672,837,942 bytes, SHA-256 `35f0e213ce091ed9b9af2a1f0755e9d39f9ccec34ab281cd4ca60d70f6479ba4`, downloaded Dec 3, 2026 |
| Conversations | 94,145; 58,787 start with a user message followed by an assistant reply |
| Kept | **52,129** after the vLLM benchmark filters (below) |

### The committed file
`sharegpt/sharegpt_v3_first_turns.jsonl.gz`: gzip, one JSON object per line.

```json
{"id": "QWJhYvA_0", "prompt": "Summarize the main ideas of Jeff Walker's Product Launch Formula ...", "prompt_tokens": 34, "output_tokens": 244}
```

| Field | Meaning |
| --- | --- |
| `id` | conversation id in the raw file |
| `prompt` | the first user message, unchanged |
| `prompt_tokens` | its length in Qwen2.5-1.5B-Instruct tokens (raw text, without the chat template) |
| `output_tokens` | length of the first assistant reply in the same tokens. Send it as `max_tokens` with `ignore_eos` to reproduce the real answer length |

Filters, the same as vLLM's benchmark (`sample_sharegpt_requests` in `benchmarks/benchmark_serving.py`):
at least 2 turns, user first and assistant second; `prompt_tokens` and `output_tokens` at least 4;
`prompt_tokens` at most 1,024 and the two together at most 2,048.

### What it looks like (Qwen2.5 tokens, the 52,129 kept requests)

| | p10 | median | p90 | p99 | mean |
| --- | --- | --- | --- | --- | --- |
| Prompt | 8 | 28 | 336 | 919 | 108 |
| Answer | 51 | 251 | 565 | 782 | 281 |

Mostly **short questions with long answers**, the opposite of the Azure conversation trace (median prompt
937 tokens, median answer 40). Testing both covers decode heavy and prefill heavy traffic.

### Rebuild it
```bash
pip install tokenizers
python3 datasets/prepare_sharegpt.py     # downloads the raw file (673 MB) and the Qwen tokenizer to datasets/raw/
```
The script checks the raw file's SHA-256 and writes the same output bytes every time.

**Content note:** these are real user conversations collected from the web. Some prompts may contain
personal details or offensive text. Use them as load, and do not quote them in the report or slides.

---

## Azure LLM Inference Trace 2024

Arrival times and token counts of real Azure LLM requests, published with **DynamoLLM** (Stojkovic et al.,
HPCA 2025, [arXiv 2408.00741](https://arxiv.org/abs/2408.00741)).
Source: [AzureLLMInferenceDataset2024](https://github.com/Azure/AzurePublicDataset/blob/master/AzureLLMInferenceDataset2024.md), CC-BY.
Columns: `TIMESTAMP`, `ContextTokens`, `GeneratedTokens`. No prompt text.

| Raw file (in `datasets/raw/`, not committed) | Requests | Covers | Size | SHA-256 (our download, Dec 3, 2026) |
| --- | --- | --- | --- | --- |
| `AzureLLMInferenceTrace_conv_1week.csv` | 27,303,999 | May 12 to 18, 2024 | 1.1 GB | `a0cc9b96...f213941` |
| `AzureLLMInferenceTrace_code_1week.csv` | 16,803,695 | from May 10, 2024 | 692 MB | `71de5c55...23a1448f` |

### How a replay file is made (`prepare_azure.py`)
1. Take one window of the trace: by default all of **Wednesday May 15, 2024 (UTC)**.
2. **Squeeze** it into 720 s, 120 times faster, so one run covers a full day's rise and fall.
3. **Keep a random share** of requests (seed 0) so the replay averages 20 requests per second. Random thinning keeps
   the daily shape and the burstiness of arrivals.
4. Drop requests longer than 8,192 tokens (prompt plus answer): 5 of 14,447 (conv), 2 of 14,397 (code).
5. **Build each prompt** to exactly `ContextTokens` Qwen2.5 tokens: a slice of the real ShareGPT text in
   `sharegpt/`, decoded, then checked by tokenizing it again (trimmed or padded by a few characters when needed).
   Every prompt matches its trace length exactly.

Each line of a replay file:

```json
{"offset_s": 0.0079, "context_tokens": 362, "generated_tokens": 7, "prompt_tokens": 362, "prompt": " 1000 wordsEnglish (US)\nWrite Chapter 8 ...", "trace_time": "2024-05-15T00:00:00.950295+00:00"}
```

| Field | Meaning |
| --- | --- |
| `offset_s` | when to send it, seconds from the start of the replay |
| `context_tokens` | prompt length in the trace; `prompt_tokens` is the length of the built text (always equal here) |
| `generated_tokens` | answer length in the trace: send as `max_tokens` with `ignore_eos` |
| `prompt` | send to `/v1/completions` as raw text; the chat endpoint would add template tokens |
| `trace_time` | the original arrival time in the trace |

The `.json` next to each file records every setting, the raw file checksum and the statistics below.

### The two replay files (May 15, 24 h squeezed into 720 s, 20 requests per second on average)

| | Conversation | Coding |
| --- | --- | --- |
| Requests | 14,442 | 14,395 |
| Requests per second, quietest to busiest 30 s | 14 to 28 (2×) | 4 to 46 (**12×**) |
| Prompt tokens, median (p90) | 998 (3,873) | 1,981 (6,464) |
| Answer tokens, median (p90) | 40 (342) | 8 (43) |

Requests per second in each 30 s of the replay:

```
conv  16 20 19 14 16 17 20 21 21 22 21 21 25 27 28 26 24 21 22 21 17 16 14 16
code  15 13 13 13  8  7  6  5  4  4  5  7 13 23 32 36 34 40 43 46 46 32 19 16
```

The **coding trace is the stronger autoscaling test**: a 12× swing between night and afternoon, so replicas must
be added and later removed. The conversation trace changes only 2×. Both are long prompts with short answers.

### Before using them in runs
- Set `MAX_MODEL_LEN=8192` for the vLLM replicas; the default 4,096 would reject about 10 percent of requests.
- **20 requests per second is a first guess.** After calibration, rebuild with `--mean-rps` so the busiest part
  needs about 3 replicas, for example `python3 datasets/prepare_azure.py --trace code --mean-rps 12`.
- The load test does not replay these files yet: that needs a new traffic shape that sends each request at its
  `offset_s`, even if earlier ones are still running.

### Rebuild
```bash
pip install tokenizers
python3 datasets/prepare_azure.py                 # conversation trace; downloads the raw CSV (1.1 GB) if missing
python3 datasets/prepare_azure.py --trace code    # coding trace (692 MB)
python3 datasets/prepare_azure.py --help          # window, squeeze, rate, length cap, seed
```
Takes about 2 minutes each. Same settings and seed give the same bytes.

## LMSYS-Chat-1M (not downloaded)

One million real conversations with 25 models, from the LMSYS Chatbot Arena:
[lmsys/lmsys-chat-1m](https://huggingface.co/datasets/lmsys/lmsys-chat-1m). Downloading needs a Hugging Face
account that has accepted the dataset's licence agreement. Read that agreement before putting any part of it
on GitHub.

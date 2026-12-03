# Datasets

Workload datasets for Relay's load tests: the three listed in `research_direction/README.md`.
Raw downloads go to `datasets/raw/`, which git ignores, because GitHub refuses files over 100 MB. What is
committed is a small file made from each raw file by a script in this folder, so anyone can rebuild it.

| Dataset | Real prompt text? | Status | Committed file |
| --- | --- | --- | --- |
| ShareGPT v3 | yes | **downloaded and prepared** | `sharegpt/sharegpt_v3_first_turns.jsonl.gz` (10 MB) |
| Azure LLM Inference Trace 2024 | no, token counts only | next: needs prompts built to the right length | not yet |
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

## Azure LLM Inference Trace 2024 (next)

The trace published with DynamoLLM (HPCA 2025): arrival times and token counts of real Azure requests,
no text. See section 4 of the top level `README.md` for what it looks like and how it will be replayed.
Source: [AzureLLMInferenceDataset2024](https://github.com/Azure/AzurePublicDataset/blob/master/AzureLLMInferenceDataset2024.md), CC-BY.
The conversation file alone is 1.1 GB, so only a prepared replay window will be committed.

## LMSYS-Chat-1M (not downloaded)

One million real conversations with 25 models, from the LMSYS Chatbot Arena:
[lmsys/lmsys-chat-1m](https://huggingface.co/datasets/lmsys/lmsys-chat-1m). Downloading needs a Hugging Face
account that has accepted the dataset's licence agreement. Read that agreement before putting any part of it
on GitHub.

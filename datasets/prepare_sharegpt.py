#!/usr/bin/env python3
"""Turn the raw ShareGPT v3 file into the compact prompt file that the load test uses.

    python3 datasets/prepare_sharegpt.py                       # downloads the raw file if missing
    python3 datasets/prepare_sharegpt.py --tokenizer PATH      # use a local Qwen tokenizer.json

Input:  datasets/raw/ShareGPT_V3_unfiltered_cleaned_split.json (673 MB, not committed; downloaded and
        checked against its SHA-256 if missing)
Output: datasets/sharegpt/sharegpt_v3_first_turns.jsonl.gz, one JSON object per line:
          {"id", "prompt", "prompt_tokens", "output_tokens"}
        prompt         the first human message of a conversation
        prompt_tokens  its length in Qwen2.5 tokens (raw text, no chat template)
        output_tokens  length of the first assistant reply in Qwen2.5 tokens: use it as max_tokens
                       with ignore_eos to reproduce the real answer length
Filters, the same as vLLM's benchmark (benchmarks/benchmark_serving.py, sample_sharegpt_requests):
  at least 2 turns, first turn from a human, second from the assistant;
  prompt_tokens >= 4 and output_tokens >= 4; prompt_tokens <= 1024 and prompt_tokens + output_tokens <= 2048.
Needs the `tokenizers` package (pip install tokenizers). Order follows the raw file; nothing is sampled,
so the output is the same on every machine.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW_URL = ("https://huggingface.co/datasets/anon8231489123/ShareGPT_Vicuna_unfiltered/resolve/main/"
           "ShareGPT_V3_unfiltered_cleaned_split.json")
RAW_SHA256 = "35f0e213ce091ed9b9af2a1f0755e9d39f9ccec34ab281cd4ca60d70f6479ba4"
TOKENIZER_URL = "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct/resolve/main/tokenizer.json"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def ensure_raw(path: Path) -> None:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {RAW_URL}\n  -> {path} (673 MB)", flush=True)
        urllib.request.urlretrieve(RAW_URL, path)  # noqa: S310, fixed public URL
    digest = sha256(path)
    if digest != RAW_SHA256:
        raise SystemExit(f"checksum mismatch for {path}: {digest}, expected {RAW_SHA256}")


def load_tokenizer(path: Path | None):
    try:
        from tokenizers import Tokenizer
    except ImportError:
        raise SystemExit("needs the tokenizers package: pip install tokenizers")
    if path is None:
        path = HERE / "raw" / "qwen2.5_tokenizer.json"
        if not path.exists():
            urllib.request.urlretrieve(TOKENIZER_URL, path)  # noqa: S310, fixed public URL
    return Tokenizer.from_file(str(path))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--raw", type=Path, default=HERE / "raw" / "ShareGPT_V3_unfiltered_cleaned_split.json")
    p.add_argument("--tokenizer", type=Path, help="Qwen2.5 tokenizer.json (default: download it to datasets/raw/)")
    p.add_argument("--out", type=Path, default=HERE / "sharegpt" / "sharegpt_v3_first_turns.jsonl.gz")
    args = p.parse_args()

    ensure_raw(args.raw)
    tok = load_tokenizer(args.tokenizer)
    conversations = json.loads(args.raw.read_text())
    pairs = [(c["id"], c["conversations"][0]["value"], c["conversations"][1]["value"]) for c in conversations
             if len(c.get("conversations", [])) >= 2
             and c["conversations"][0].get("from") == "human" and c["conversations"][1].get("from") == "gpt"]
    lengths = tok.encode_batch([x for _, prompt, answer in pairs for x in (prompt, answer)])
    kept = 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    # mtime=0 keeps the gzip bytes identical on every run, so git sees no change when nothing changed.
    with gzip.GzipFile(args.out, "wb", mtime=0) as f:
        for i, (cid, prompt, _answer) in enumerate(pairs):
            n_in, n_out = len(lengths[2 * i].ids), len(lengths[2 * i + 1].ids)
            if n_in < 4 or n_out < 4 or n_in > 1024 or n_in + n_out > 2048:
                continue
            row = {"id": cid, "prompt": prompt, "prompt_tokens": n_in, "output_tokens": n_out}
            f.write((json.dumps(row, ensure_ascii=False) + "\n").encode())
            kept += 1
    print(f"{len(conversations)} conversations, {len(pairs)} with a human then assistant turn, "
          f"{kept} kept after filters -> {args.out} ({args.out.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

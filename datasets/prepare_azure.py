#!/usr/bin/env python3
"""Make a replay file from the Azure LLM Inference Trace 2024: real arrival pattern and token lengths, with prompts.

    python3 datasets/prepare_azure.py                                  # conversation trace, defaults below
    python3 datasets/prepare_azure.py --trace code --mean-rps 10

The trace (published with DynamoLLM, HPCA 2025) has only TIMESTAMP, ContextTokens and GeneratedTokens. This script:
  1. reads one time window of the raw CSV (default: all of Wednesday May 15, 2024, UTC)
  2. squeezes that window into --duration-s seconds (default 24 h into 720 s, 120x faster)
  3. keeps a seeded random share of requests so the squeezed replay averages --mean-rps requests per second
     (random thinning keeps the daily shape and the burstiness of arrivals)
  4. drops requests whose prompt plus answer exceed --max-len tokens (counted and reported)
  5. gives each request a prompt of exactly ContextTokens Qwen2.5 tokens: a slice of real ShareGPT text
     (datasets/sharegpt/), decoded to text and checked by tokenizing it again
Output (both committed):
  datasets/azure/<name>.jsonl.gz  one request per line, sorted by time:
    {"offset_s", "context_tokens", "generated_tokens", "prompt_tokens", "prompt", "trace_time"}
    offset_s          when to send it, seconds from the start of the replay
    context_tokens    prompt length from the trace; prompt_tokens is the length of the text actually built
    generated_tokens  answer length from the trace: send as max_tokens with ignore_eos
    prompt            send to /v1/completions as raw text (no chat template, so the length stays exact)
  datasets/azure/<name>.json      every setting, raw file checksum, and summary statistics
Same inputs and --seed give the same output bytes. Needs: pip install tokenizers
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import random
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW = HERE / "raw"
URLS = {
    "conv": "https://github.com/Azure/AzurePublicDataset/releases/download/dataset-llm-2024/AzureLLMInferenceTrace_conv_1week.csv",
    "code": "https://github.com/Azure/AzurePublicDataset/releases/download/dataset-llm-2024/AzureLLMInferenceTrace_code_1week.csv",
}
# SHA-256 of the files downloaded on Dec 3, 2026 (the release publishes no checksum).
SHA256 = {
    "conv": "a0cc9b969a9bbf0fd811802cbf4323edd3a209ace791e3799ad4f9207f213941",
    "code": "71de5c55cbc35f8f1ed0b6b7806b4cd1e9764b0058469725a6aac98023a1448f",
}
TOKENIZER_URL = "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct/resolve/main/tokenizer.json"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def raw_trace(trace: str) -> Path:
    path = RAW / Path(URLS[trace]).name
    if not path.exists():
        RAW.mkdir(parents=True, exist_ok=True)
        print(f"downloading {URLS[trace]} -> {path}", flush=True)
        urllib.request.urlretrieve(URLS[trace], path)  # noqa: S310, fixed public URL
    digest = sha256(path)
    if digest != SHA256[trace]:
        print(f"WARNING: {path.name} SHA-256 {digest} differs from the Dec 3, 2026 download {SHA256[trace]}",
              file=sys.stderr)
    return path


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text)  # e.g. 2024-05-12 00:00:00.001163+00:00


def read_window(path: Path, start: datetime, end: datetime) -> list:
    """(seconds since start, context, generated) for every request in [start, end). The file is time sorted."""
    rows = []
    first_day, last_day = start.strftime("%Y-%m-%d"), (end - timedelta(microseconds=1)).strftime("%Y-%m-%d")
    with path.open() as f:
        reader = csv.reader(f)
        next(reader)
        for ts, ctx, gen in reader:
            day = ts[:10]
            if day < first_day:
                continue
            if day > last_day:
                break
            t = parse_time(ts)
            if start <= t < end:
                rows.append(((t - start).total_seconds(), int(ctx), int(gen)))
    return rows


def load_tokenizer(path: Path | None):
    try:
        from tokenizers import Tokenizer
    except ImportError:
        raise SystemExit("needs the tokenizers package: pip install tokenizers")
    if path is None:
        path = RAW / "qwen2.5_tokenizer.json"
        if not path.exists():
            RAW.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(TOKENIZER_URL, path)  # noqa: S310, fixed public URL
    return Tokenizer.from_file(str(path))


class PromptMaker:
    """Cuts prompts of an exact token length out of one long stream of real ShareGPT text."""

    def __init__(self, tok, sharegpt: Path, rng: random.Random) -> None:
        self.tok, self.rng = tok, rng
        prompts = [json.loads(line)["prompt"] for line in gzip.open(sharegpt, "rt", encoding="utf-8")]
        self.ids: list = []
        for enc in tok.encode_batch(prompts):
            self.ids.extend(enc.ids)
        if len(self.ids) < 20000:
            raise SystemExit("ShareGPT token stream is too short")

    def count(self, text: str) -> int:
        return len(self.tok.encode(text).ids)

    def make(self, n: int) -> tuple:
        """(text, its token count). Decoding a slice can merge or split tokens at the edges, so adjust and retry."""
        if n <= 0:
            return "", 0
        take = n
        best = ("", 0)
        for _ in range(8):
            take = max(1, min(take, len(self.ids) - 1))
            start = self.rng.randrange(0, len(self.ids) - take)
            text = self.tok.decode(self.ids[start:start + take])
            got = self.count(text)
            if got == n:
                return text, got
            if abs(got - n) < abs(best[1] - n) or not best[0]:
                best = (text, got)
            take += n - got
        return self.trim_or_pad(best[0], n)

    def trim_or_pad(self, text: str, n: int) -> tuple:
        """Final fix for the last few tokens: drop characters from the end, or add short words."""
        got = self.count(text)
        for _ in range(64):
            if got == n:
                break
            text = text[:-1] if got > n else text + " ok"
            got = self.count(text)
        return text, got


def percentiles(xs: list) -> dict:
    s = sorted(xs)
    pick = lambda q: s[int(q * (len(s) - 1))] if s else None  # noqa: E731
    return {"p10": pick(.1), "p50": pick(.5), "p90": pick(.9), "p99": pick(.99), "max": s[-1] if s else None,
            "mean": round(sum(s) / len(s), 1) if s else None}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--trace", choices=["conv", "code"], default="conv")
    p.add_argument("--start", default="2024-05-15T00:00:00+00:00", help="window start, ISO time with zone")
    p.add_argument("--window-hours", type=float, default=24.0, help="length of the trace window")
    p.add_argument("--duration-s", type=float, default=720.0, help="length of the replay after squeezing")
    p.add_argument("--mean-rps", type=float, default=20.0, help="average requests per second in the replay; "
                   "set after calibration so the busiest part needs about 3 replicas")
    p.add_argument("--max-len", type=int, default=8192, help="drop requests with prompt + answer above this "
                   "(must not exceed MAX_MODEL_LEN of the vLLM replicas)")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--tokenizer", type=Path, help="Qwen2.5 tokenizer.json (default: downloaded to datasets/raw/)")
    p.add_argument("--sharegpt", type=Path, default=HERE / "sharegpt" / "sharegpt_v3_first_turns.jsonl.gz")
    p.add_argument("--name", help="output name (default built from the settings)")
    args = p.parse_args()

    start = datetime.fromisoformat(args.start).astimezone(timezone.utc)
    window_s = args.window_hours * 3600.0
    end = start + timedelta(seconds=window_s)
    squeeze = window_s / args.duration_s
    path = raw_trace(args.trace)
    print(f"reading {path.name} from {start.isoformat()} for {args.window_hours:g} h", flush=True)
    window = read_window(path, start, end)
    if not window:
        raise SystemExit("no requests in that window (the conv trace covers May 12-18, code May 10-17, 2024)")

    rng = random.Random(args.seed)
    keep_share = min(1.0, args.mean_rps * args.duration_s / len(window))
    sampled = [r for r in window if rng.random() < keep_share]
    kept = [r for r in sampled if r[1] + r[2] <= args.max_len]
    dropped_long = len(sampled) - len(kept)

    tok = load_tokenizer(args.tokenizer)
    maker = PromptMaker(tok, args.sharegpt, rng)
    name = args.name or (f"azure_{args.trace}_{start:%Y%m%d}_{args.window_hours:g}h_in_{args.duration_s:g}s"
                         f"_{args.mean_rps:g}rps")
    out_dir = HERE / "azure"
    out_dir.mkdir(parents=True, exist_ok=True)
    data_path, meta_path = out_dir / f"{name}.jsonl.gz", out_dir / f"{name}.json"
    exact = 0
    per_bin: dict = {}
    with gzip.GzipFile(data_path, "wb", mtime=0) as f:
        for t, ctx, gen in kept:
            text, got = maker.make(ctx)
            exact += got == ctx
            offset = round(t / squeeze, 4)
            per_bin[int(offset // 30)] = per_bin.get(int(offset // 30), 0) + 1
            trace_time = (start + timedelta(seconds=t)).isoformat()
            row = {"offset_s": offset, "context_tokens": ctx, "generated_tokens": gen, "prompt_tokens": got,
                   "prompt": text, "trace_time": trace_time}
            f.write((json.dumps(row, ensure_ascii=False) + "\n").encode())

    rates = [per_bin.get(i, 0) / 30.0 for i in range(int(args.duration_s // 30))]
    meta = {
        "source": {"dataset": "Azure LLM Inference Trace 2024 (DynamoLLM, HPCA 2025)", "trace": args.trace,
                   "url": URLS[args.trace], "file": path.name, "sha256": sha256(path), "license": "CC-BY"},
        "settings": {"start": start.isoformat(), "window_hours": args.window_hours, "duration_s": args.duration_s,
                     "squeeze_factor": round(squeeze, 3), "mean_rps_target": args.mean_rps,
                     "keep_share": keep_share, "max_len": args.max_len, "seed": args.seed,
                     "prompt_text": "slices of datasets/sharegpt/sharegpt_v3_first_turns.jsonl.gz, Qwen2.5 tokens",
                     "endpoint": "/v1/completions, raw prompt, max_tokens=generated_tokens, ignore_eos=true"},
        "counts": {"requests_in_window": len(window), "sampled": len(sampled),
                   "dropped_too_long": dropped_long, "kept": len(kept),
                   "prompt_length_exact": exact, "prompt_length_off": len(kept) - exact},
        "replay_rps_per_30s": {"min": min(rates), "max": max(rates), "mean": round(len(kept) / args.duration_s, 2)},
        "context_tokens": percentiles([r[1] for r in kept]),
        "generated_tokens": percentiles([r[2] for r in kept]),
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps(meta["counts"]), json.dumps(meta["replay_rps_per_30s"]))
    print(f"wrote {data_path} ({data_path.stat().st_size / 1e6:.1f} MB) and {meta_path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

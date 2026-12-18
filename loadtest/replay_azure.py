#!/usr/bin/env python3
"""Replay prepared Azure 2024 or ShareGPT v3 traces (.jsonl.gz) against an OpenAI /v1/completions endpoint.

Writes RESULTS_DIR/requests.csv with columns: start, ttft_s, latency_s, ok
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import gzip
import json
import os
import random
import time
from pathlib import Path
from typing import Any, Dict, List

import aiohttp

REPO_ROOT = Path(__file__).resolve().parent.parent
AZURE = REPO_ROOT / "datasets" / "azure"
SHAREGPT = REPO_ROOT / "datasets" / "sharegpt" / "sharegpt_v3_first_turns.jsonl.gz"
TRACE_FILES = {
    "azure_conv": AZURE / "azure_conv_20240515_24h_in_720s_20rps.jsonl.gz",
    "azure_code": AZURE / "azure_code_20240515_24h_in_720s_20rps.jsonl.gz",
    "sharegpt": SHAREGPT,
    # 1 hour runs: the same day squeezed 24 times instead of 120. Too big for GitHub; build them on Burst with
    #   python3 datasets/prepare_azure.py --trace conv --duration-s 3600   (and --trace code)
    "azure_conv_1h": AZURE / "azure_conv_20240515_24h_in_3600s_20rps.jsonl.gz",
    "azure_code_1h": AZURE / "azure_code_20240515_24h_in_3600s_20rps.jsonl.gz",
    "sharegpt_1h": SHAREGPT,
    # 2 hour runs: two days (May 15-16) squeezed 24 times, the same squeeze and 20 req/s as the 1 hour runs. Build with
    #   python3 datasets/prepare_azure.py --trace conv --window-hours 48 --duration-s 7200   (and --trace code)
    "azure_conv_2h": AZURE / "azure_conv_20240515_48h_in_7200s_20rps.jsonl.gz",
    "azure_code_2h": AZURE / "azure_code_20240515_48h_in_7200s_20rps.jsonl.gz",
}
# ShareGPT has no arrival times: the replay draws them. 720 s: 15 req/s, 60 req/s from 120 to 420 s, then 15.
# The 1 hour run stretches the same shape 5 times: 60 req/s from 600 to 2100 s.
SHAREGPT_DURATION_S = {"sharegpt": 720.0, "sharegpt_1h": 3600.0}


def build_sharegpt_schedule(
    raw_items: List[Dict[str, Any]],
    duration_s: float = 720.0,
    base_rps: float = 15.0,
    peak_rps: float = 60.0,
    seed: int = 42,
) -> List[Dict[str, Any]]:
    """Assign realistic Poisson arrival offsets (s) to ShareGPT prompts with a mid-run surge.

    The surge covers the same share of the run at any length: 120 to 420 s of 720 s, 600 to 2100 s of 3600 s.
    """
    rng = random.Random(seed)
    scheduled: List[Dict[str, Any]] = []
    t = 0.0
    surge_start, surge_end = duration_s * 120.0 / 720.0, duration_s * 420.0 / 720.0
    while t < duration_s:
        # Surge to exercise cluster autoscaling under decode-heavy ShareGPT traffic
        rps = peak_rps if surge_start <= t <= surge_end else base_rps
        t += rng.expovariate(rps)
        if t >= duration_s:
            break
        item = rng.choice(raw_items)
        scheduled.append({
            "offset_s": round(t, 4),
            "prompt": item["prompt"],
            "prompt_tokens": int(item["prompt_tokens"]),
            "generated_tokens": int(item["output_tokens"]),
        })
    return scheduled


async def send_one(
    session: aiohttp.ClientSession,
    url: str,
    model_id: str,
    req: Dict[str, Any],
    replay_start: float,
    records: List[Dict[str, Any]],
) -> None:
    delay = req["offset_s"] - (time.time() - replay_start)
    if delay > 0:
        await asyncio.sleep(delay)

    payload = {
        "model": model_id,
        "prompt": req["prompt"],
        "max_tokens": int(req["generated_tokens"]),
        "temperature": 0.0,
        "ignore_eos": True,
        "stream": True,
    }

    start_time = time.time()
    ttft_s = None
    ok = False

    try:
        async with session.post(url, json=payload) as resp:
            if resp.status == 200:
                async for raw_line in resp.content:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if line.startswith("data: ") and line != "data: [DONE]":
                        if ttft_s is None:
                            ttft_s = time.time() - start_time
                ok = ttft_s is not None
    except Exception:
        ok = False

    latency_s = time.time() - start_time
    if ttft_s is None:
        ttft_s = latency_s

    records.append({
        "start": round(start_time, 4),
        "ttft_s": round(ttft_s, 4),
        "latency_s": round(latency_s, 4),
        "ok": int(ok),
    })


def schedule(trace_name: str, raw_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if trace_name.startswith("sharegpt") or "offset_s" not in raw_items[0]:
        return build_sharegpt_schedule(raw_items, duration_s=SHAREGPT_DURATION_S.get(trace_name, 720.0))
    return raw_items


def check_lengths(requests: List[Dict[str, Any]], max_len: int) -> None:
    """Stop before sending anything if a request's prompt plus answer would not fit in vLLM's --max-model-len.

    vLLM rejects such a request with HTTP 400, which would show up as a failed request in the results.
    Lengths are Qwen2.5 tokens counted when the dataset was prepared (prompt_tokens + generated_tokens).
    """
    totals = [int(r["prompt_tokens"]) + int(r["generated_tokens"]) for r in requests if "prompt_tokens" in r]
    if len(totals) < len(requests):
        raise SystemExit(f"[Replay] {len(requests) - len(totals)} requests have no prompt_tokens; cannot check lengths")
    over = sum(t > max_len for t in totals)
    print(f"[Replay] Length check: longest prompt + answer is {max(totals)} tokens; limit {max_len}; over the limit: {over}")
    if over:
        raise SystemExit(f"[Replay] {over} requests exceed {max_len} tokens; re-prepare the dataset with a lower --max-len")


async def run_replay(trace_name: str, trace_path: Path, host: str, model_id: str, results_dir: Path,
                     max_len: int) -> None:
    with gzip.open(trace_path, "rt", encoding="utf-8") as f:
        raw_items = [json.loads(line) for line in f if line.strip()]

    trace_requests = schedule(trace_name, raw_items)

    print(f"[Replay] Loaded {len(trace_requests)} requests from {trace_path.name}")
    check_lengths(trace_requests, max_len)
    url = f"{host.rstrip('/')}/v1/completions"
    records: List[Dict[str, Any]] = []

    timeout = aiohttp.ClientTimeout(total=120.0)
    connector = aiohttp.TCPConnector(limit=512)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        replay_start = time.time()
        tasks = [
            asyncio.create_task(send_one(session, url, model_id, req, replay_start, records))
            for req in trace_requests
        ]
        await asyncio.gather(*tasks)

    results_dir.mkdir(parents=True, exist_ok=True)
    out_csv = results_dir / "requests.csv"
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["start", "ttft_s", "latency_s", "ok"])
        writer.writeheader()
        writer.writerows(records)

    ok_count = sum(r["ok"] for r in records)
    print(f"[Replay] Wrote {len(records)} rows ({ok_count} ok) to {out_csv}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay Azure 2024 or ShareGPT v3 traces against vLLM")
    parser.add_argument("--trace", choices=list(TRACE_FILES.keys()), default="sharegpt", help="Prepared trace name")
    parser.add_argument("--trace-file", type=Path, default=None, help="Optional custom .jsonl.gz trace path")
    parser.add_argument("--host", type=str, default="http://127.0.0.1:8000", help="Target router or vLLM URL")
    parser.add_argument("--model-id", type=str, default=os.environ.get("MODEL_ID", "Qwen/Qwen2.5-1.5B-Instruct"))
    parser.add_argument("--results-dir", type=Path, default=Path(os.environ.get("RESULTS_DIR", ".")))
    parser.add_argument("--max-len", type=int, default=int(os.environ.get("MAX_MODEL_LEN", 8192)),
                        help="vLLM --max-model-len; stop if any prompt + answer is longer (default: MAX_MODEL_LEN, else 8192)")
    parser.add_argument("--check-only", action="store_true", help="Run the length check and exit without sending")
    args = parser.parse_args()

    trace_path = args.trace_file or TRACE_FILES[args.trace]
    if not trace_path.exists():
        hint = ""
        if args.trace.startswith("azure") and args.trace.endswith(("_1h", "_2h")):
            kind = args.trace.split("_")[1]
            span = "--duration-s 3600" if args.trace.endswith("_1h") else "--window-hours 48 --duration-s 7200"
            hint = (f"\nBuild it once on Burst: bash datasets/join_raw.sh && "
                    f"python3 datasets/prepare_azure.py --trace {kind} {span}")
        raise SystemExit(f"Trace file not found: {trace_path}{hint}")

    if args.check_only:
        with gzip.open(trace_path, "rt", encoding="utf-8") as f:
            raw_items = [json.loads(line) for line in f if line.strip()]
        items = schedule(args.trace, raw_items)
        print(f"[Replay] Loaded {len(items)} requests from {trace_path.name}")
        check_lengths(items, args.max_len)
        return
    asyncio.run(run_replay(args.trace, trace_path, args.host, args.model_id, args.results_dir, args.max_len))


if __name__ == "__main__":
    main()

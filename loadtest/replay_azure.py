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
TRACE_FILES = {
    "azure_conv": REPO_ROOT / "datasets" / "azure" / "azure_conv_20240515_24h_in_720s_20rps.jsonl.gz",
    "azure_code": REPO_ROOT / "datasets" / "azure" / "azure_code_20240515_24h_in_720s_20rps.jsonl.gz",
    "sharegpt": REPO_ROOT / "datasets" / "sharegpt" / "sharegpt_v3_first_turns.jsonl.gz",
}


def build_sharegpt_schedule(
    raw_items: List[Dict[str, Any]],
    duration_s: float = 720.0,
    base_rps: float = 25.0,
    peak_rps: float = 120.0,
    seed: int = 42,
) -> List[Dict[str, Any]]:
    """Assign realistic Poisson arrival offsets (s) to ShareGPT prompts with a mid-run surge."""
    rng = random.Random(seed)
    scheduled: List[Dict[str, Any]] = []
    t = 0.0
    while t < duration_s:
        # Surge in [120s, 420s] to exercise cluster autoscaling under decode-heavy ShareGPT traffic
        rps = peak_rps if 120.0 <= t <= 420.0 else base_rps
        t += rng.expovariate(rps)
        if t >= duration_s:
            break
        item = rng.choice(raw_items)
        scheduled.append({
            "offset_s": round(t, 4),
            "prompt": item["prompt"],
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


async def run_replay(trace_name: str, trace_path: Path, host: str, model_id: str, results_dir: Path) -> None:
    with gzip.open(trace_path, "rt", encoding="utf-8") as f:
        raw_items = [json.loads(line) for line in f if line.strip()]

    if trace_name == "sharegpt" or "offset_s" not in raw_items[0]:
        trace_requests = build_sharegpt_schedule(raw_items)
    else:
        trace_requests = raw_items

    print(f"[Replay] Loaded {len(trace_requests)} requests from {trace_path.name}")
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
    args = parser.parse_args()

    trace_path = args.trace_file or TRACE_FILES[args.trace]
    if not trace_path.exists():
        raise FileNotFoundError(f"Trace file not found: {trace_path}")

    asyncio.run(run_replay(args.trace, trace_path, args.host, args.model_id, args.results_dir))


if __name__ == "__main__":
    main()

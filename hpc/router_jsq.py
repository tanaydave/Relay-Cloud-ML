#!/usr/bin/env python3
"""Relay HPC router with one central first-come-first-served queue: the routing of Strategy C2.

Every request joins ONE queue in arrival order, and the oldest request is always sent first, to the healthy
replica with the LOWEST score:

    score = C2_W_QUEUE * in_flight / C2_SLOTS
          + C2_W_KV    * kv_cache_use
          - C2_NEW_BONUS * max(0, 1 - age / C2_NEW_WINDOW_S)

    in_flight     requests this router sent to the replica that have not finished (how much queue built up there)
    kv_cache_use  the replica's vllm:gpu_cache_usage_perc (or kv_cache_usage_perc), 0 to 1, read every 2 s
    age           seconds since the router first saw the replica healthy: a new replica gets a bonus that
                  fades to 0, so the backlog moves onto it at once

KV use only decides which replica wins; it never holds a request back. A request waits in the router only
while EVERY replica already has C2_SLOTS requests in flight (C2_HOLD=1, default; 256 is vLLM's batch limit,
so such a request would only wait inside vLLM). A replica that becomes ready then takes the oldest waiting
requests first. C2_HOLD=0 sends every request at once. A request that waited C2_QUEUE_TIMEOUT_S gets 503.
--policy jsq uses the same queue with no KV term and no bonus: fewest requests in flight (plain JSQ).

GET /router/status reports replicas, in flight, KV use, scores and `queued`; the autoscaler adds `queued`
to vLLM's waiting count, so B and C see the whole backlog.

    python3 hpc/router_jsq.py --port 8000 --registry /scratch/$USER/relay/registry/<job> --policy score
"""
import argparse
import asyncio
import inspect
import os
import time
from collections import deque
from typing import Deque, Dict, List, Optional

import aiohttp
from aiohttp import web

SLOTS = int(os.environ.get("C2_SLOTS", "256"))
W_QUEUE = float(os.environ.get("C2_W_QUEUE", "1.0"))
W_KV = float(os.environ.get("C2_W_KV", "1.0"))
NEW_BONUS = float(os.environ.get("C2_NEW_BONUS", "0.3"))
NEW_WINDOW_S = float(os.environ.get("C2_NEW_WINDOW_S", "120"))
HOLD = os.environ.get("C2_HOLD", "1") == "1"
QUEUE_TIMEOUT_S = float(os.environ.get("C2_QUEUE_TIMEOUT_S", "110"))
KV_INTERVAL_S = float(os.environ.get("C2_KV_INTERVAL_S", "2"))

policy = "score"
registry_dir = ""
healthy: List[str] = []                 # healthy endpoints, sorted
in_flight: Dict[str, int] = {}          # endpoint -> requests sent and not finished
kv_use: Dict[str, float] = {}           # endpoint -> last KV cache use, 0 to 1
first_seen: Dict[str, float] = {}       # endpoint -> monotonic time first seen healthy (never reset)
queue: Deque[asyncio.Future] = deque()  # waiting requests, oldest first; each future gets its endpoint
rr_index = 0
stats = {"dispatched": 0, "queue_timeouts": 0, "queue_cancelled": 0}


class QueueTimeout(Exception):
    pass


def score(ep: str, now: float) -> float:
    s = W_QUEUE * in_flight.get(ep, 0) / SLOTS
    if policy == "score":
        s += W_KV * kv_use.get(ep, 0.0)
        age = now - first_seen.get(ep, now)
        s -= NEW_BONUS * max(0.0, 1.0 - age / NEW_WINDOW_S) if NEW_WINDOW_S > 0 else 0.0
    return s


def pick() -> Optional[str]:
    """Lowest score among replicas that can take a request; ties go round robin."""
    global rr_index
    candidates = [ep for ep in healthy if not HOLD or in_flight.get(ep, 0) < SLOTS]
    if not candidates:
        return None
    start = rr_index % len(candidates)
    rr_index += 1
    ordered = candidates[start:] + candidates[:start]
    now = time.monotonic()
    return min(ordered, key=lambda ep: score(ep, now))


def dispatch() -> None:
    """Hand the oldest waiting requests to replicas while one can take them. Runs on the event loop only."""
    while queue:
        fut = queue[0]
        if fut.done():  # its client gave up, or it timed out
            queue.popleft()
            continue
        ep = pick()
        if ep is None:
            return
        queue.popleft()
        in_flight[ep] = in_flight.get(ep, 0) + 1
        stats["dispatched"] += 1
        fut.set_result(ep)


def release(ep: str) -> None:
    in_flight[ep] = max(0, in_flight.get(ep, 0) - 1)
    dispatch()


def queued() -> int:
    return sum(1 for f in queue if not f.done())


def read_kv(text: str) -> Optional[float]:
    # vLLM renamed vllm:gpu_cache_usage_perc to vllm:kv_cache_usage_perc; some versions publish both.
    name = "kv_cache_usage_perc" if "kv_cache_usage_perc" in text else "gpu_cache_usage_perc"
    value = None
    for line in text.splitlines():
        if name in line and not line.startswith("#"):
            try:
                value = float(line.split()[-1])
            except ValueError:
                pass
    return value


async def health_check_loop() -> None:
    """Every 5 s: health check every registered replica, then let new replicas take waiting requests."""
    global healthy
    timeout = aiohttp.ClientTimeout(total=2.0)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            current = []
            if os.path.isdir(registry_dir):
                for fname in sorted(os.listdir(registry_dir)):
                    fpath = os.path.join(registry_dir, fname)
                    if not os.path.isfile(fpath):
                        continue
                    try:
                        with open(fpath) as f:
                            endpoint = f.read().strip()
                        if not endpoint:
                            continue
                        async with session.get(f"http://{endpoint}/health") as resp:
                            if resp.status == 200:
                                current.append(endpoint)
                    except Exception:
                        pass
            now = time.monotonic()
            for ep in current:
                first_seen.setdefault(ep, now)
            healthy = sorted(set(current))
            dispatch()
            await asyncio.sleep(5.0)


async def kv_loop() -> None:
    """Every KV_INTERVAL_S: read each healthy replica's KV cache use from its /metrics."""
    timeout = aiohttp.ClientTimeout(total=1.5)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async def one(ep: str) -> None:
            try:
                async with session.get(f"http://{ep}/metrics") as resp:
                    if resp.status == 200:
                        value = read_kv(await resp.text())
                        if value is not None:
                            kv_use[ep] = value
            except Exception:
                pass
        while True:
            if healthy:
                await asyncio.gather(*(one(ep) for ep in list(healthy)))
            await asyncio.sleep(KV_INTERVAL_S)


async def router_status(request: web.Request) -> web.Response:
    now = time.monotonic()
    return web.json_response({
        "routing_policy": policy,
        "healthy_replicas": healthy,
        "count": len(healthy),
        "active_requests": {ep: in_flight.get(ep, 0) for ep in healthy},
        "kv_cache": {ep: kv_use.get(ep) for ep in healthy},
        "age_s": {ep: round(now - first_seen.get(ep, now), 1) for ep in healthy},
        "scores": {ep: round(score(ep, now), 4) for ep in healthy},
        "queued": queued(),
        **stats,
        "settings": {"slots": SLOTS, "w_queue": W_QUEUE, "w_kv": W_KV, "new_bonus": NEW_BONUS,
                     "new_window_s": NEW_WINDOW_S, "hold": HOLD, "queue_timeout_s": QUEUE_TIMEOUT_S},
    })


def _expire(fut: asyncio.Future) -> None:
    if not fut.done():
        fut.set_exception(QueueTimeout())


async def forward(request: web.Request, endpoint: str, headers: Dict[str, str], body: bytes) -> web.StreamResponse:
    client = request.app["client_session"]
    upstream = None
    response = None
    try:
        upstream = await client.request(request.method, f"http://{endpoint}{request.rel_url}", headers=headers,
                                        data=body, timeout=aiohttp.ClientTimeout(total=120.0))
        response = web.StreamResponse(
            status=upstream.status, reason=upstream.reason,
            headers={k: v for k, v in upstream.headers.items()
                     if k.lower() not in ("content-length", "content-encoding", "transfer-encoding")})
        await response.prepare(request)
        async for chunk in upstream.content.iter_any():
            await response.write(chunk)
        await response.write_eof()
        return response
    except Exception as e:
        if response is not None and response.prepared:
            return response  # the stream already started; the client sees it end early
        return web.Response(status=502, text=f"Bad Gateway: {e}")
    finally:
        # Closing the upstream connection makes vLLM abort the request. With cancel on disconnect (see run()),
        # this also runs when the client gives up, so vLLM stops working for nobody.
        if upstream is not None:
            upstream.close()


async def proxy_handler(request: web.Request) -> web.StreamResponse:
    # Read the request before it takes a place in the queue or a slot on a replica.
    body = await request.read()
    headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length")}

    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    queue.append(fut)
    dispatch()
    timer = loop.call_later(QUEUE_TIMEOUT_S, _expire, fut)
    try:
        endpoint = await fut
    except QueueTimeout:
        stats["queue_timeouts"] += 1
        return web.Response(status=503, text=f"No replica free within {QUEUE_TIMEOUT_S:g} s")
    except asyncio.CancelledError:
        # The client went away. If a replica was already assigned, give the slot back.
        if fut.done() and not fut.cancelled() and fut.exception() is None:
            release(fut.result())
        else:
            stats["queue_cancelled"] += 1
        raise
    finally:
        timer.cancel()

    try:
        return await forward(request, endpoint, headers, body)
    finally:
        release(endpoint)


async def on_startup(app: web.Application) -> None:
    app["client_session"] = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0))
    app["tasks"] = [asyncio.create_task(health_check_loop()), asyncio.create_task(kv_loop())]


async def on_cleanup(app: web.Application) -> None:
    for task in app["tasks"]:
        task.cancel()
    await app["client_session"].close()


def run(app: web.Application, **kwargs) -> None:
    """Start the server. ROUTER_CANCEL_ON_DISCONNECT=1 (default) cancels a request's handler when its client
    disconnects (aiohttp 3.9+ does not by default): a waiting request leaves the queue, a running one is
    aborted on vLLM. Set 0 to reproduce runs made before Dec 14, 2026."""
    cancel = os.environ.get("ROUTER_CANCEL_ON_DISCONNECT", "1") == "1"
    if "handler_cancellation" in inspect.signature(web.run_app).parameters:
        kwargs["handler_cancellation"] = cancel
    elif not cancel:
        print("[Router-C2] this aiohttp always cancels on disconnect; ROUTER_CANCEL_ON_DISCONNECT=0 has no effect")
    print(f"[Router-C2] cancel on client disconnect: {kwargs.get('handler_cancellation', True)}", flush=True)
    web.run_app(app, **kwargs)


def main() -> None:
    global registry_dir, policy
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8000, help="Router listen port")
    parser.add_argument("--registry", type=str, default=None, help="Registry directory path")
    parser.add_argument("--policy", choices=["score", "jsq"],
                        default=os.environ.get("ROUTER_POLICY", "score") if os.environ.get("ROUTER_POLICY")
                        in ("score", "jsq") else "score",
                        help="score: C2 (queue, KV, new replica); jsq: fewest requests in flight")
    args = parser.parse_args()
    policy = args.policy

    netid = os.environ.get("NETID", os.environ.get("USER", ""))
    registry_dir = args.registry or os.environ.get("REGISTRY") or (
        os.environ.get("RELAY_SCRATCH", f"/scratch/{netid}/relay") + "/registry")

    print(f"[Router-C2] port {args.port}, policy {policy}, registry {registry_dir}, slots {SLOTS}, "
          f"weights queue {W_QUEUE} kv {W_KV} new bonus {NEW_BONUS} over {NEW_WINDOW_S:g} s, hold {HOLD}",
          flush=True)
    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/router/status", router_status)
    app.router.add_route("*", "/{tail:.*}", proxy_handler)
    run(app, host="0.0.0.0", port=args.port, access_log=None)


if __name__ == "__main__":
    main()

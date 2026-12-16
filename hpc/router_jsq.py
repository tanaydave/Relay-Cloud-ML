import argparse
import asyncio
import os
import time
from typing import Dict, List
import aiohttp
from aiohttp import web

healthy_replicas: List[str] = []
active_requests: Dict[str, int] = {}
replica_index = 0
registry_dir = ""
MAX_IN_FLIGHT = int(os.environ.get("JSQ_MAX_IN_FLIGHT", "280"))
slot_cond: asyncio.Condition = None


async def health_check_loop():
    """Poll /health on every registered replica every 5s."""
    global healthy_replicas
    timeout = aiohttp.ClientTimeout(total=2.0)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            current_healthy = []
            if os.path.isdir(registry_dir):
                for fname in sorted(os.listdir(registry_dir)):
                    fpath = os.path.join(registry_dir, fname)
                    if not os.path.isfile(fpath):
                        continue
                    try:
                        with open(fpath, "r") as f:
                            endpoint = f.read().strip()
                        if not endpoint:
                            continue
                        url = f"http://{endpoint}/health"
                        async with session.get(url) as resp:
                            if resp.status == 200:
                                current_healthy.append(endpoint)
                    except Exception:
                        pass
            healthy_replicas = sorted(list(set(current_healthy)))
            if slot_cond is not None:
                async with slot_cond:
                    slot_cond.notify_all()
            await asyncio.sleep(5.0)


async def router_status(request: web.Request):
    return web.json_response({
        "routing_policy": "jsq",
        "healthy_replicas": healthy_replicas,
        "active_requests": {ep: active_requests.get(ep, 0) for ep in healthy_replicas},
        "count": len(healthy_replicas)
    })


def pick_endpoint() -> str:
    """Join-Shortest-Queue: pick replica with fewest in-flight requests, tie-breaking by round-robin."""
    global replica_index
    start = replica_index % len(healthy_replicas)
    replica_index += 1
    ordered = healthy_replicas[start:] + healthy_replicas[:start]
    return min(ordered, key=lambda ep: active_requests.get(ep, 0))


async def acquire_endpoint(timeout_s: float = 115.0) -> str:
    """Wait for a healthy replica with < MAX_IN_FLIGHT requests, picking the shortest queue (JSQ)."""
    deadline = time.monotonic() + timeout_s
    async with slot_cond:
        while True:
            if healthy_replicas:
                ep = pick_endpoint()
                if MAX_IN_FLIGHT <= 0 or active_requests.get(ep, 0) < MAX_IN_FLIGHT:
                    active_requests[ep] = active_requests.get(ep, 0) + 1
                    return ep
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if not healthy_replicas:
                    return ""
                ep = pick_endpoint()
                active_requests[ep] = active_requests.get(ep, 0) + 1
                return ep
            try:
                await asyncio.wait_for(slot_cond.wait(), timeout=min(remaining, 1.0))
            except asyncio.TimeoutError:
                pass


async def proxy_handler(request: web.Request):
    if not healthy_replicas:
        return web.Response(status=503, text="No healthy vLLM replicas available")

    endpoint = await acquire_endpoint()
    if not endpoint:
        return web.Response(status=503, text="No healthy vLLM replicas available")

    target_url = f"http://{endpoint}{request.rel_url}"
    headers = dict(request.headers)
    headers.pop("Host", None)
    headers.pop("Content-Length", None)
    body = await request.read()

    timeout = aiohttp.ClientTimeout(total=120.0)
    client = request.app["client_session"]

    try:
        async with client.request(
            method=request.method,
            url=target_url,
            headers=headers,
            data=body,
            timeout=timeout
        ) as upstream_resp:
            response = web.StreamResponse(
                status=upstream_resp.status,
                reason=upstream_resp.reason,
                headers={
                    k: v for k, v in upstream_resp.headers.items()
                    if k.lower() not in ("content-length", "content-encoding", "transfer-encoding")
                }
            )
            await response.prepare(request)

            async for chunk in upstream_resp.content.iter_any():
                await response.write(chunk)

            await response.write_eof()
            return response
    except Exception as e:
        return web.Response(status=502, text=f"Bad Gateway: {str(e)}")
    finally:
        active_requests[endpoint] = max(0, active_requests.get(endpoint, 1) - 1)
        async with slot_cond:
            slot_cond.notify(1)


async def on_startup(app: web.Application):
    global slot_cond
    slot_cond = asyncio.Condition()
    connector = aiohttp.TCPConnector(limit=0)
    app["client_session"] = aiohttp.ClientSession(connector=connector)
    app["checker_task"] = asyncio.create_task(health_check_loop())


async def on_cleanup(app: web.Application):
    app["checker_task"].cancel()
    await app["client_session"].close()


def main():
    global registry_dir
    parser = argparse.ArgumentParser(description="Relay HPC JSQ (Queue-Aware) Router")
    parser.add_argument("--port", type=int, default=8000, help="Router listen port")
    parser.add_argument("--registry", type=str, default=None, help="Registry directory path")
    args = parser.parse_args()

    netid = os.environ.get("NETID", os.environ.get("USER", "mp7264"))
    registry_dir = args.registry or os.environ.get(
        "RELAY_SCRATCH", f"/scratch/{netid}/relay"
    ) + "/registry"

    print(f"[Router-JSQ] Starting on port {args.port}, watching registry: {registry_dir}")

    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/router/status", router_status)
    app.router.add_route("*", "/{tail:.*}", proxy_handler)

    web.run_app(app, host="0.0.0.0", port=args.port, access_log=None)


if __name__ == "__main__":
    main()

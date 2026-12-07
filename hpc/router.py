"""Relay HPC router: one address for the load generator, spread over the healthy vLLM replicas.

    python3 hpc/router.py --port 8000 --registry /scratch/$USER/relay/registry [--routing rr|jsq]

Replicas register by writing host:port to a file in --registry; every 5 s the router reads it and keeps
the replicas that answer /health.
Routing:
  rr   round robin (default): replicas take turns, whatever their load.
  jsq  join the shortest queue: each request goes to the replica with the fewest requests in flight
       from this router (sent and not yet finished, so both running and waiting in vLLM). Ties go round
       robin. Counted in the router, so the count is exact at every request, with no 15 s metrics delay.
       A replica that just started has 0 in flight, so it takes new requests until it catches up.
GET /router/status shows the routing mode, the healthy replicas and the requests in flight on each.
"""
import argparse
import asyncio
import glob
import os
from collections import defaultdict
from typing import DefaultDict, List
import aiohttp
from aiohttp import web

healthy_replicas: List[str] = []
replica_index = 0
registry_dir = ""
routing_mode = "rr"
in_flight: DefaultDict[str, int] = defaultdict(int)  # endpoint -> requests sent and not finished


def pick_replica() -> str:
    """Choose the replica for the next request. Assumes healthy_replicas is not empty."""
    global replica_index
    n = len(healthy_replicas)
    start = replica_index % n
    replica_index += 1
    if routing_mode == "rr":
        return healthy_replicas[start]
    # jsq: scan from the round robin position, so equal queues still take turns
    order = [healthy_replicas[(start + i) % n] for i in range(n)]
    return min(order, key=lambda ep: in_flight[ep])


async def health_check_loop():
    global healthy_replicas
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2.0)) as session:
        while True:
            current_replicas = []
            if os.path.isdir(registry_dir):
                files = glob.glob(os.path.join(registry_dir, "*"))
                for f in files:
                    try:
                        with open(f, "r") as fp:
                            endpoint = fp.read().strip()
                            if endpoint:
                                current_replicas.append(endpoint)
                    except Exception:
                        pass

            verified = []
            for ep in current_replicas:
                url = f"http://{ep}/health"
                try:
                    async with session.get(url) as resp:
                        if resp.status == 200:
                            verified.append(ep)
                except Exception:
                    pass

            healthy_replicas = sorted(list(set(verified)))
            await asyncio.sleep(5)


async def router_status(request: web.Request):
    return web.json_response({
        "routing": routing_mode,
        "healthy_replicas": healthy_replicas,
        "count": len(healthy_replicas),
        "in_flight": {ep: in_flight[ep] for ep in healthy_replicas},
    })


async def proxy_handler(request: web.Request):
    if not healthy_replicas:
        return web.Response(status=503, text="No healthy vLLM replicas available")

    endpoint = pick_replica()
    in_flight[endpoint] += 1
    try:
        return await forward(request, endpoint)
    finally:
        in_flight[endpoint] -= 1


async def forward(request: web.Request, endpoint: str) -> web.StreamResponse:
    """Send the request to one replica and stream its answer back."""
    target_url = f"http://{endpoint}{request.rel_url}"

    headers = dict(request.headers)
    headers.pop("Host", None)
    headers.pop("Content-Length", None)

    body = await request.read()

    timeout = aiohttp.ClientTimeout(total=120.0)
    client = request.app["client_session"]

    try:
        req = client.request(
            method=request.method,
            url=target_url,
            headers=headers,
            data=body,
            timeout=timeout
        )
        upstream_resp = await req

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
        upstream_resp.close()
        return response
    except Exception as e:
        return web.Response(status=502, text=f"Bad Gateway: {str(e)}")


async def on_startup(app: web.Application):
    connector = aiohttp.TCPConnector(limit=0)
    app["client_session"] = aiohttp.ClientSession(connector=connector)
    app["checker_task"] = asyncio.create_task(health_check_loop())


async def on_cleanup(app: web.Application):
    app["checker_task"].cancel()
    await app["client_session"].close()


def main():
    global registry_dir, routing_mode
    parser = argparse.ArgumentParser(description="Relay HPC router (round robin or join the shortest queue)")
    parser.add_argument("--port", type=int, default=8000, help="Router listen port")
    parser.add_argument("--registry", type=str, default=None, help="Registry directory path")
    parser.add_argument("--routing", choices=["rr", "jsq"], default=os.environ.get("ROUTING", "rr"),
                        help="rr = round robin, jsq = join the shortest queue (default: $ROUTING or rr)")
    args = parser.parse_args()
    routing_mode = args.routing

    netid = os.environ.get("NETID", os.environ.get("USER", "mp7264"))
    registry_dir = args.registry or os.environ.get(
        "RELAY_SCRATCH", f"/scratch/{netid}/relay"
    ) + "/registry"

    print(f"[Router] Starting on port {args.port}, routing={routing_mode}, watching registry: {registry_dir}")
    os.makedirs(registry_dir, exist_ok=True)

    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    app.router.add_get("/router/status", router_status)
    app.router.add_route("*", "/{path:.*}", proxy_handler)

    web.run_app(app, host="0.0.0.0", port=args.port)


if __name__ == "__main__":
    main()

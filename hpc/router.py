import argparse
import asyncio
import inspect
import glob
import os
import sys
from typing import Dict, List
import aiohttp
from aiohttp import web

healthy_replicas: List[str] = []
active_requests: Dict[str, int] = {}
replica_index = 0
registry_dir = ""
routing_policy = "rr"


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
        "routing_policy": routing_policy,
        "healthy_replicas": healthy_replicas,
        "active_requests": {ep: active_requests.get(ep, 0) for ep in healthy_replicas},
        "count": len(healthy_replicas),
        "queued": 0,  # this router has no queue of its own; waiting happens inside vLLM
    })


def pick_endpoint() -> str:
    global replica_index
    if routing_policy == "jsq":
        # Join-Shortest-Queue: pick replica with fewest in-flight requests, tie-breaking by round-robin
        start = replica_index % len(healthy_replicas)
        replica_index += 1
        ordered = healthy_replicas[start:] + healthy_replicas[:start]
        return min(ordered, key=lambda ep: active_requests.get(ep, 0))
    endpoint = healthy_replicas[replica_index % len(healthy_replicas)]
    replica_index += 1
    return endpoint


async def proxy_handler(request: web.Request):
    # Read the body before counting the request against a replica: if the client hangs up here,
    # nothing has been counted yet, so JSQ's in-flight counts cannot leak.
    body = await request.read()
    headers = dict(request.headers)
    headers.pop("Host", None)
    headers.pop("Content-Length", None)

    if not healthy_replicas:  # checked after the await above, so the list cannot empty before pick_endpoint
        return web.Response(status=503, text="No healthy vLLM replicas available")
    endpoint = pick_endpoint()
    active_requests[endpoint] = active_requests.get(endpoint, 0) + 1
    target_url = f"http://{endpoint}{request.rel_url}"

    timeout = aiohttp.ClientTimeout(total=120.0)
    client = request.app["client_session"]

    upstream_resp = None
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
        return response
    except Exception as e:
        return web.Response(status=502, text=f"Bad Gateway: {str(e)}")
    finally:
        # Closing the upstream connection makes vLLM abort the request. With cancel on disconnect
        # (see run()), this also runs when the client gives up, so vLLM stops working for nobody.
        if upstream_resp is not None:
            upstream_resp.close()
        active_requests[endpoint] = max(0, active_requests.get(endpoint, 1) - 1)


async def on_startup(app: web.Application):
    connector = aiohttp.TCPConnector(limit=0)
    app["client_session"] = aiohttp.ClientSession(connector=connector)
    app["checker_task"] = asyncio.create_task(health_check_loop())


async def on_cleanup(app: web.Application):
    app["checker_task"].cancel()
    await app["client_session"].close()


def main():
    global registry_dir, routing_policy
    parser = argparse.ArgumentParser(description="Relay HPC Router")
    parser.add_argument("--port", type=int, default=8000, help="Router listen port")
    parser.add_argument("--registry", type=str, default=None, help="Registry directory path")
    parser.add_argument(
        "--routing",
        type=str,
        choices=["rr", "jsq"],
        default=os.environ.get("ROUTER_POLICY", "rr"),
        help="Routing policy: rr (round-robin) or jsq (join-shortest-queue)"
    )
    args = parser.parse_args()
    routing_policy = args.routing

    netid = os.environ.get("NETID", os.environ.get("USER", ""))
    registry_dir = args.registry or os.environ.get(
        "RELAY_SCRATCH", f"/scratch/{netid}/relay"
    ) + "/registry"

    print(f"[Router] Starting on port {args.port} (policy={routing_policy}), watching registry: {registry_dir}")
    os.makedirs(registry_dir, exist_ok=True)

    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    app.router.add_get("/router/status", router_status)
    app.router.add_route("*", "/{path:.*}", proxy_handler)

    run(app, host="0.0.0.0", port=args.port)


def run(app: web.Application, **kwargs) -> None:
    """Start the server. ROUTER_CANCEL_ON_DISCONNECT=1 (default) cancels a request's handler when its client
    disconnects; aiohttp 3.9+ does not do this by default, so requests the load generator had abandoned
    kept running on vLLM. Set 0 to reproduce runs made before Dec 14, 2026."""
    cancel = os.environ.get("ROUTER_CANCEL_ON_DISCONNECT", "1") == "1"
    if "handler_cancellation" in inspect.signature(web.run_app).parameters:
        kwargs["handler_cancellation"] = cancel
    elif not cancel:
        print("[Router] this aiohttp always cancels on disconnect; ROUTER_CANCEL_ON_DISCONNECT=0 has no effect")
    print(f"[Router] cancel on client disconnect: {kwargs.get('handler_cancellation', True)}")
    web.run_app(app, **kwargs)


if __name__ == "__main__":
    main()

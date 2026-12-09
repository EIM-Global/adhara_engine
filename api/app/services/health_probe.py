"""HTTP health probes for site containers.

A site is reached over the engine's Docker network first (container IP or
name — what works from the worker container under Docker Compose), then via
its host port on localhost (what works when the worker runs on the host).
Probes ignore HTTP(S)_PROXY settings: these are always local addresses.
"""

from __future__ import annotations

import asyncio
import time

import httpx

NETWORK_NAME = "adhara-engine-net"


def candidate_urls(
    path: str | None,
    *,
    container_port: int | None,
    host_port: int | None = None,
    container_ip: str | None = None,
    container_name: str | None = None,
) -> list[str]:
    path = path or "/"
    if not path.startswith("/"):
        path = "/" + path
    urls = []
    if container_port:
        for host in (container_ip, container_name):
            if host:
                urls.append(f"http://{host}:{container_port}{path}")
    if host_port:
        urls.append(f"http://localhost:{host_port}{path}")
    return urls


async def probe(urls: list[str], timeout: float = 3.0) -> tuple[int | None, str | None, str | None]:
    """Try each URL in turn. Returns (status_code, url, error) for the first that answers."""
    last_error = None
    async with httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False) as client:
        for url in urls:
            try:
                resp = await client.get(url)
                return resp.status_code, url, None
            except httpx.HTTPError as e:
                last_error = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
    return None, None, last_error


def container_ip(container) -> str | None:
    nets = (container.attrs.get("NetworkSettings") or {}).get("Networks") or {}
    net = nets.get(NETWORK_NAME) or next(iter(nets.values()), None) or {}
    return net.get("IPAddress") or None


async def wait_until_healthy(
    container,
    *,
    container_port: int,
    host_port: int | None,
    path: str | None,
    timeout: int,
    log=None,
) -> tuple[bool, str]:
    """Wait for a just-started container to answer HTTP on its health path.

    Healthy = it is still running and answers with any status below 500 (the
    process is up and serving; a 404 on "/" from an API still counts). With
    timeout <= 0 only checks that the container didn't exit straight away.
    Returns (healthy, reason).
    """
    log = log or (lambda _m: None)
    deadline = time.monotonic() + max(timeout, 0)
    last = "no response yet"
    first = True
    while True:
        await asyncio.to_thread(container.reload)
        state = container.attrs.get("State") or {}
        if state.get("Status") in ("exited", "dead") or (state.get("Restarting") and not first):
            code = state.get("ExitCode")
            return False, f"the container stopped (exit code {code}) instead of serving"
        if timeout <= 0:
            if first:
                first = False
                await asyncio.sleep(3)
                continue
            return True, "container is running (health check disabled)"
        first = False
        urls = candidate_urls(path, container_port=container_port, host_port=host_port,
                              container_ip=container_ip(container), container_name=container.name)
        status, url, err = await probe(urls)
        if status is not None and status < 500:
            log(f"Health check passed: GET {url} → {status}")
            return True, f"{url} answered {status}"
        last = f"HTTP {status} from {url}" if status is not None else (err or "no response")
        if time.monotonic() >= deadline:
            return False, f"no healthy response from {path or '/'} within {timeout}s ({last})"
        await asyncio.sleep(1)

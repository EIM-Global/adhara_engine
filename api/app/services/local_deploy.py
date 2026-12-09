"""Local Docker deployment target using Docker SDK for Python."""

import asyncio
import io
import logging
import tarfile
import tempfile
from pathlib import Path
from typing import AsyncIterator

import docker
from docker.errors import ContainerError, ImageNotFound, NotFound

from app.core import hostnames
from app.core.config import settings
from app.services import health_probe, storage, registry_auth
from app.services.deploy_target import DeployConfig, DeployResult, DeployTarget

logger = logging.getLogger(__name__)

NETWORK_NAME = "adhara-engine-net"


class _Unhealthy(Exception):
    def __init__(self, reason: str, container_logs: str = ""):
        super().__init__(reason)
        self.container_logs = container_logs


def _tail_logs(container, lines: int = 40) -> str:
    try:
        return container.logs(tail=lines).decode(errors="replace").strip()
    except Exception:
        return ""


def _container_name(config: DeployConfig) -> str:
    """Generate container name: ae-{tenant}-{workspace}-{site}."""
    return f"ae-{config.tenant_slug}-{config.workspace_slug}-{config.site_slug}"


def _build_runtime_env(config: DeployConfig) -> dict:
    """Storage env vars, overridden by the site's own runtime env vars."""
    env = dict(getattr(config.storage, "env", None) or {})
    env.update(config.runtime_env or {})
    return env


def _default_hostname(config: DeployConfig) -> str:
    """Default hostname: {site}.{workspace}.{tenant}.{PLATFORM_DOMAIN}."""
    return hostnames.site_hostname(config.site_slug, config.workspace_slug, config.tenant_slug)


def _traefik_labels(config: DeployConfig) -> dict:
    """Generate Traefik Docker labels for automatic routing."""
    name = _container_name(config)
    hostname = _default_hostname(config)

    # Build Host rule: default hostname + any custom domains
    hosts = [f"Host(`{hostname}`)"]
    for domain in (config.custom_domains or []):
        hosts.append(f"Host(`{domain}`)")
    host_rule = " || ".join(hosts)

    labels = {
        "traefik.enable": "true",
        f"traefik.http.routers.{name}.rule": host_rule,
        f"traefik.http.routers.{name}.entrypoints": "web",
        # Host-specific site routes must beat the engine's path-only routes
        # (/api, /health, /v2 at priority 100-300), or a site's own /api would
        # be answered by the engine.
        f"traefik.http.routers.{name}.priority": "1000",
        f"traefik.http.services.{name}.loadbalancer.server.port": str(config.container_port),
    }

    # HTTPS: always for custom domains; for the default hostname when SITES_HTTPS
    # is on (a .localhost name can't get a public certificate).
    secure_hosts = [f"Host(`{d}`)" for d in (config.custom_domains or [])]
    if hostnames.https_enabled():
        secure_hosts.insert(0, f"Host(`{hostname}`)")
    if secure_hosts:
        labels[f"traefik.http.routers.{name}-secure.rule"] = " || ".join(secure_hosts)
        labels[f"traefik.http.routers.{name}-secure.entrypoints"] = "websecure"
        labels[f"traefik.http.routers.{name}-secure.priority"] = "1000"
        labels[f"traefik.http.routers.{name}-secure.tls.certresolver"] = "letsencrypt"
        labels[f"traefik.http.routers.{name}-secure.service"] = name

    return labels


class LocalDeployTarget(DeployTarget):
    """Deploys containers on the local Docker daemon."""

    def __init__(self):
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    async def deploy(self, config: DeployConfig) -> DeployResult:
        """Start a new version safely.

        1. Get the image first — a failed build/pull leaves the running site alone.
        2. Stop the current container and set it aside (renamed, not removed).
        3. Start the new one and wait for it to pass its health check.
        4. Healthy: remove the old container. Not healthy: remove the new one and
           start the old one again, so a bad release never takes the site down.
        """
        container_name = _container_name(config)
        build_logs: list[str] = []
        timeout = config.health_timeout if config.health_timeout is not None else settings.deploy_health_timeout

        try:
            image_tag = await self._resolve_image(config, build_logs)
        except Exception as e:
            logger.error(f"Deploy failed for {container_name}: {e}")
            return DeployResult(success=False, error=str(e), logs="\n".join(build_logs),
                                restored_previous=await asyncio.to_thread(self._still_serving, container_name))

        plan = config.storage
        if plan is not None and not plan.empty:
            # Volumes and folders first: if storage isn't usable the running site is untouched.
            try:
                await asyncio.to_thread(storage.prepare, self.client, plan, image_tag, build_logs.append)
            except Exception as e:
                logger.error(f"Deploy failed for {container_name}: storage: {e}")
                return DeployResult(success=False, error=f"Storage could not be prepared: {e}",
                                    logs="\n".join(build_logs),
                                    restored_previous=await asyncio.to_thread(self._still_serving, container_name))
            for note in plan.notes:
                build_logs.append(f"Storage: {note}")

        try:
            previous = await asyncio.to_thread(self._set_aside_existing, container_name, build_logs.append)
        except Exception as e:
            logger.error(f"Deploy failed for {container_name}: could not stop the current container: {e}")
            return DeployResult(success=False, error=f"Could not stop the current container: {e}",
                                logs="\n".join(build_logs))
        new = None
        try:
            env = _build_runtime_env(config)
            self._ensure_network()
            labels = {
                "adhara.engine": "true",
                "adhara.site_id": config.site_id,
                "adhara.site_slug": config.site_slug,
                "adhara.tenant_slug": config.tenant_slug,
                "adhara.workspace_slug": config.workspace_slug,
                "adhara.container_port": str(config.container_port),
                "adhara.host_port": str(config.host_port or ""),
            }
            labels.update(_traefik_labels(config))

            # Both host port mapping (direct access) and Traefik labels (hostname routing)
            new = await asyncio.to_thread(
                self._start_container,
                image=image_tag,
                name=container_name,
                ports={f"{config.container_port}/tcp": config.host_port},
                environment=env,
                network=NETWORK_NAME,
                labels=labels,
                restart_policy={"Name": "unless-stopped"},
                mounts=list(plan.mounts) if plan else [],
                files=dict(plan.files) if plan else {},
            )
            build_logs.append(f"Container {container_name} started ({new.short_id}); waiting for it to be healthy")
            healthy, reason = await health_probe.wait_until_healthy(
                new, container_port=config.container_port, host_port=config.host_port,
                path=config.health_check_path, timeout=timeout, log=build_logs.append,
            )
            if not healthy:
                raise _Unhealthy(reason, _tail_logs(new))
        except Exception as e:
            unhealthy = isinstance(e, _Unhealthy)
            error = f"New version failed its health check: {e}" if unhealthy else str(e)
            if unhealthy and e.container_logs:
                build_logs.append("── Last log lines of the failed container ──")
                build_logs.append(e.container_logs)
            logger.error(f"Deploy failed for {container_name}: {error}")
            await asyncio.to_thread(self._discard, new)
            restored = False
            if previous is not None:
                restored = await asyncio.to_thread(self._restore, previous, container_name, build_logs.append)
                if restored:
                    error += " — the previous version was restored and is still serving."
            return DeployResult(success=False, error=error, logs="\n".join(build_logs),
                                restored_previous=restored)

        if previous is not None:
            await asyncio.to_thread(self._discard, previous)
        await asyncio.to_thread(storage.cleanup_bucket_volumes, self.client, config.site_id,
                                set(plan.volume_names) if plan else set())
        logger.info(f"Container {container_name} started: {new.short_id}")
        return DeployResult(
            success=True,
            container_id=new.id,
            image_tag=image_tag,
            host_port=config.host_port,
            container_port=config.container_port,
            logs="\n".join(build_logs),
        )

    # ── switch-over helpers (blocking; run in a thread) ─────────────────

    def _still_serving(self, container_name: str) -> bool:
        """After a failure before the switch-over: is the current version still up?"""
        try:
            return self.client.containers.get(container_name).status == "running"
        except Exception:
            return False

    def _start_container(self, *, files: dict, mounts: list, **kwargs):
        """Create, copy credential files in, then start (files never touch an image or volume)."""
        container = self.client.containers.create(detach=True, mounts=mounts or None, **kwargs)
        try:
            if files:
                container.put_archive("/", storage.tar_files(files))
            container.start()
            container.reload()
        except Exception:
            container.remove(force=True)
            raise
        return container

    def _set_aside_existing(self, container_name: str, log) -> object | None:
        """Stop the running container and rename it out of the way. Returns it (or None)."""
        aside = f"{container_name}-previous"
        try:  # a leftover from an interrupted deploy
            self.client.containers.get(aside).remove(force=True)
        except NotFound:
            pass
        try:
            old = self.client.containers.get(container_name)
        except NotFound:
            return None
        if old.status != "running":
            old.remove(force=True)  # nothing serving; nothing worth restoring
            return None
        old.stop(timeout=10)
        old.rename(aside)
        log(f"Previous container stopped and kept as {aside} until the new one is healthy")
        return old

    def _discard(self, container) -> None:
        if container is None:
            return
        try:
            container.remove(force=True)
        except NotFound:
            pass
        except Exception as e:  # never let cleanup hide the real result
            logger.warning(f"Could not remove container {getattr(container, 'name', '?')}: {e}")

    def _restore(self, previous, container_name: str, log) -> bool:
        try:
            previous.rename(container_name)
            previous.start()
            log(f"Previous version restored ({container_name})")
            return True
        except Exception as e:
            logger.error(f"Could not restore previous container {container_name}: {e}")
            log(f"Could not restore the previous container: {e}")
            return False

    async def _resolve_image(self, config: DeployConfig, build_logs: list[str]) -> str:
        """Get the Docker image — build it or pull it depending on source_type."""
        if config.source_type == "git_repo":
            return await self._build_from_git(config, build_logs)
        elif config.source_type == "docker_image":
            # Pre-built image — use the local copy, pulling it (with the stored
            # registry login) only if the daemon doesn't have it.
            tag = config.source_url or config.image_tag
            if not tag:
                raise ValueError("No image tag or source_url provided for docker_image source")
            return await asyncio.to_thread(
                registry_auth.ensure_image, self.client, tag, config.registry_auth,
                log=build_logs.append,
            )
        elif config.source_type == "docker_registry":
            return await self._pull_from_registry(config, build_logs)
        elif config.source_type == "upload":
            return await self._build_from_upload(config, build_logs)
        else:
            raise ValueError(f"Unknown source_type: {config.source_type}")

    async def _build_from_git(self, config: DeployConfig, build_logs: list[str]) -> str:
        """Clone git repo and build Docker image."""
        tag = f"ae-{config.site_slug}:latest"
        build_logs.append(f"Cloning {config.source_url}...")

        with tempfile.TemporaryDirectory() as tmpdir:
            # Clone repo
            proc = await asyncio.create_subprocess_exec(
                "git", "clone", "--depth=1", config.source_url, tmpdir,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(f"Git clone failed: {stderr.decode()}")
            build_logs.append("Clone complete.")

            # Build image
            dockerfile_path = config.dockerfile_path or "Dockerfile"
            build_logs.append(f"Building image {tag} from {dockerfile_path}...")

            buildargs = dict(config.build_env or {})
            image, logs = self.client.images.build(
                path=tmpdir,
                dockerfile=dockerfile_path,
                tag=tag,
                buildargs=buildargs,
                rm=True,
            )
            for chunk in logs:
                if "stream" in chunk:
                    build_logs.append(chunk["stream"].strip())

            build_logs.append(f"Image built: {tag}")
            return tag

    async def _pull_from_registry(self, config: DeployConfig, build_logs: list[str]) -> str:
        """Pull image from a Docker registry."""
        image_ref = config.source_url
        if not image_ref:
            raise ValueError("No source_url provided for docker_registry source")

        return await asyncio.to_thread(
            registry_auth.pull_image, self.client, image_ref, config.registry_auth, build_logs.append
        )

    async def _build_from_upload(self, config: DeployConfig, build_logs: list[str]) -> str:
        """Build from uploaded source archive (tarball/zip stored in MinIO)."""
        # The source_url for upload type points to the MinIO path
        # For now, we treat it like a local path or pre-extracted directory
        tag = f"ae-{config.site_slug}:latest"
        build_logs.append(f"Building from uploaded source: {tag}")

        if not config.source_url:
            raise ValueError("No source path provided for upload source")

        buildargs = dict(config.build_env or {})
        image, logs = self.client.images.build(
            path=config.source_url,
            dockerfile=config.dockerfile_path or "Dockerfile",
            tag=tag,
            buildargs=buildargs,
            rm=True,
        )
        for chunk in logs:
            if "stream" in chunk:
                build_logs.append(chunk["stream"].strip())

        build_logs.append(f"Image built: {tag}")
        return tag

    async def _cleanup_existing(self, container_name: str):
        """Stop and remove an existing container with this name."""
        try:
            container = self.client.containers.get(container_name)
            logger.info(f"Stopping existing container {container_name}")
            container.stop(timeout=10)
            container.remove()
        except NotFound:
            pass

    def _ensure_network(self):
        """Ensure the adhara-engine-net network exists."""
        try:
            self.client.networks.get(NETWORK_NAME)
        except NotFound:
            self.client.networks.create(NETWORK_NAME, driver="bridge")

    async def stop(self, container_name: str) -> None:
        try:
            container = self.client.containers.get(container_name)
            container.stop(timeout=10)
            logger.info(f"Container {container_name} stopped")
        except NotFound:
            raise ValueError(f"Container {container_name} not found")

    async def restart(self, container_name: str) -> None:
        try:
            container = self.client.containers.get(container_name)
            container.restart(timeout=10)
            logger.info(f"Container {container_name} restarted")
        except NotFound:
            raise ValueError(f"Container {container_name} not found")

    async def logs(self, container_name: str, follow: bool = False, tail: int = 100) -> AsyncIterator[str]:
        try:
            container = self.client.containers.get(container_name)
            if follow:
                for line in container.logs(stream=True, follow=True, tail=tail):
                    yield line.decode("utf-8", errors="replace").rstrip()
            else:
                output = container.logs(tail=tail).decode("utf-8", errors="replace")
                for line in output.splitlines():
                    yield line
        except NotFound:
            raise ValueError(f"Container {container_name} not found")

    async def status(self, container_name: str) -> dict:
        try:
            container = self.client.containers.get(container_name)
            return {
                "container_id": container.short_id,
                "name": container_name,
                "status": container.status,
                "image": container.image.tags[0] if container.image.tags else "unknown",
                "ports": container.ports,
            }
        except NotFound:
            return {
                "name": container_name,
                "status": "not_found",
            }

    async def set_env(self, container_name: str, env: dict) -> None:
        """Update env vars by recreating the container with new env."""
        try:
            container = self.client.containers.get(container_name)
            # Get current config
            image = container.image
            ports = container.ports
            labels = container.labels
            network = NETWORK_NAME

            # Stop and remove
            container.stop(timeout=10)
            container.remove()

            # Recreate with new env
            self.client.containers.run(
                image=image,
                name=container_name,
                detach=True,
                ports=ports,
                environment=env,
                network=network,
                labels=labels,
                restart_policy={"Name": "unless-stopped"},
            )
            logger.info(f"Container {container_name} recreated with new env vars")
        except NotFound:
            raise ValueError(f"Container {container_name} not found")

    async def remove(self, container_name: str) -> None:
        try:
            container = self.client.containers.get(container_name)
            container.stop(timeout=10)
            container.remove()
        except NotFound:
            pass

"""HTTP client wrapper for the Adhara Engine API."""

import time

import httpx

from adhara_engine_cli import config

DEFAULT_BASE_URL = config.DEFAULT_URL
PIPELINE_TERMINAL = ("succeeded", "failed", "cancelled")
JOB_TERMINAL = ("succeeded", "failed", "timed_out", "cancelled")


class EngineClient:
    """Synchronous HTTP client for the Adhara Engine API."""

    def __init__(self, base_url: str | None = None, token: str | None = None):
        # Flag > env > ~/.config/adhara-engine/config.json > localhost
        self.base_url, self.token = config.resolve(base_url, token)
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self._client = httpx.Client(base_url=self.base_url, timeout=30.0, headers=headers)

    def _request(self, method: str, path: str, **kwargs) -> dict | list:
        resp = self._client.request(method, path, **kwargs)
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except Exception:
                detail = resp.text
            raise EngineAPIError(resp.status_code, detail)
        if resp.status_code == 204:
            return {}
        return resp.json()

    # ── Tenants ──────────────────────────────────────────────────────────

    def create_tenant(self, name: str, email: str, plan: str = "free", slug: str | None = None) -> dict:
        body = {"name": name, "owner_email": email, "plan": plan}
        if slug:
            body["slug"] = slug
        return self._request("POST", "/api/v1/tenants", json=body)

    def list_tenants(self) -> list:
        return self._request("GET", "/api/v1/tenants")

    def get_tenant(self, tenant_id: str) -> dict:
        return self._request("GET", f"/api/v1/tenants/{tenant_id}")

    def update_tenant(self, tenant_id: str, **kwargs) -> dict:
        return self._request("PATCH", f"/api/v1/tenants/{tenant_id}", json=kwargs)

    def delete_tenant(self, tenant_id: str) -> dict:
        return self._request("DELETE", f"/api/v1/tenants/{tenant_id}")

    # ── Workspaces ───────────────────────────────────────────────────────

    def create_workspace(self, tenant_id: str, name: str,
                         adhara_api_url: str | None = None,
                         adhara_api_key: str | None = None, slug: str | None = None) -> dict:
        payload: dict = {"name": name}
        if slug:
            payload["slug"] = slug
        if adhara_api_url:
            payload["adhara_api_url"] = adhara_api_url
        if adhara_api_key:
            payload["adhara_api_key"] = adhara_api_key
        return self._request("POST", f"/api/v1/tenants/{tenant_id}/workspaces", json=payload)

    def list_workspaces(self, tenant_id: str) -> list:
        return self._request("GET", f"/api/v1/tenants/{tenant_id}/workspaces")

    def get_workspace(self, workspace_id: str) -> dict:
        return self._request("GET", f"/api/v1/workspaces/{workspace_id}")

    def update_workspace(self, workspace_id: str, **kwargs) -> dict:
        return self._request("PATCH", f"/api/v1/workspaces/{workspace_id}", json=kwargs)

    def delete_workspace(self, workspace_id: str) -> dict:
        return self._request("DELETE", f"/api/v1/workspaces/{workspace_id}")

    # ── Sites ────────────────────────────────────────────────────────────

    def create_site(self, workspace_id: str, name: str, source_type: str,
                    source_url: str | None = None, container_port: int = 3000,
                    deploy_target: str = "local", **kwargs) -> dict:
        payload = {
            "name": name,
            "source_type": source_type,
            "container_port": container_port,
            "deploy_target": deploy_target,
        }
        if source_url:
            payload["source_url"] = source_url
        payload.update(kwargs)
        return self._request("POST", f"/api/v1/workspaces/{workspace_id}/sites", json=payload)

    def list_sites(self, workspace_id: str) -> list:
        return self._request("GET", f"/api/v1/workspaces/{workspace_id}/sites")

    def get_site(self, site_id: str) -> dict:
        return self._request("GET", f"/api/v1/sites/{site_id}")

    def update_site(self, site_id: str, **kwargs) -> dict:
        return self._request("PATCH", f"/api/v1/sites/{site_id}", json=kwargs)

    def delete_site(self, site_id: str) -> dict:
        return self._request("DELETE", f"/api/v1/sites/{site_id}")

    # ── Deployments ──────────────────────────────────────────────────────

    def deploy_site(self, site_id: str) -> dict:
        return self._request("POST", f"/api/v1/sites/{site_id}/deploy")

    def stop_site(self, site_id: str) -> dict:
        return self._request("POST", f"/api/v1/sites/{site_id}/stop")

    def restart_site(self, site_id: str) -> dict:
        return self._request("POST", f"/api/v1/sites/{site_id}/restart")

    def site_logs(self, site_id: str, tail: int = 100) -> dict:
        return self._request("GET", f"/api/v1/sites/{site_id}/logs", params={"tail": tail})

    def site_status(self, site_id: str) -> dict:
        return self._request("GET", f"/api/v1/sites/{site_id}/status")

    def list_deployments(self, site_id: str) -> list:
        return self._request("GET", f"/api/v1/sites/{site_id}/deployments")

    # ── Pipelines ──────────────────────────────────────────────────────────

    def list_pipelines(self, site_id: str) -> list:
        return self._request("GET", f"/api/v1/sites/{site_id}/pipelines")

    def get_pipeline(self, pipeline_run_id: str) -> dict:
        return self._request("GET", f"/api/v1/pipelines/{pipeline_run_id}")

    def cancel_pipeline(self, pipeline_run_id: str) -> dict:
        return self._request("POST", f"/api/v1/pipelines/{pipeline_run_id}/cancel")

    def retry_pipeline(self, pipeline_run_id: str) -> dict:
        return self._request("POST", f"/api/v1/pipelines/{pipeline_run_id}/retry")

    # ── Env Vars ─────────────────────────────────────────────────────────

    def list_env(self, site_id: str) -> list:
        return self._request("GET", f"/api/v1/sites/{site_id}/env")

    def set_env(self, site_id: str, key: str, value: str, scope: str = "runtime") -> dict:
        return self._request("PUT", f"/api/v1/sites/{site_id}/env", json={
            "vars": [{"key": key, "value": value, "scope": scope}],
        })

    def unset_env(self, site_id: str, key: str) -> dict:
        return self._request("DELETE", f"/api/v1/sites/{site_id}/env/{key}")

    # ── Domains ──────────────────────────────────────────────────────────

    def add_domain(self, site_id: str, domain: str) -> dict:
        return self._request("POST", f"/api/v1/sites/{site_id}/domains", json={"domain": domain})

    def list_domains(self, site_id: str) -> list:
        return self._request("GET", f"/api/v1/sites/{site_id}/domains")

    def remove_domain(self, site_id: str, domain: str) -> dict:
        return self._request("DELETE", f"/api/v1/sites/{site_id}/domains/{domain}")

    def verify_domain(self, site_id: str, domain: str) -> dict:
        return self._request("POST", f"/api/v1/sites/{site_id}/domains/{domain}/verify")

    # ── Ports ────────────────────────────────────────────────────────────

    def list_ports(self) -> list:
        return self._request("GET", "/api/v1/ports")

    def set_port(self, site_id: str, host_port: int | None = None,
                 container_port: int | None = None) -> dict:
        payload = {}
        if host_port is not None:
            payload["host_port"] = host_port
        if container_port is not None:
            payload["container_port"] = container_port
        return self._request("PATCH", f"/api/v1/sites/{site_id}/ports", json=payload)

    # ── Registry ──────────────────────────────────────────────────────────

    def list_registry(self) -> dict:
        return self._request("GET", "/api/v1/registry")

    def registry_health(self) -> dict:
        return self._request("GET", "/api/v1/registry/health")

    def get_registry_repo(self, repository: str) -> dict:
        return self._request("GET", f"/api/v1/registry/{repository}")

    def get_registry_repo_detail(self, repository: str) -> dict:
        return self._request("GET", f"/api/v1/registry/{repository}/detail")

    def delete_registry_tag(self, repository: str, tag: str) -> dict:
        return self._request("DELETE", f"/api/v1/registry/{repository}/tags/{tag}")

    def delete_registry_repo(self, repository: str) -> dict:
        return self._request("DELETE", f"/api/v1/registry/{repository}")

    # ── Source uploads / apps (agent workflows) ─────────────────────────

    def push_source_archive(self, site_id: str, archive: bytes, *, runtime: str | None = None,
                            start_command: str | None = None, deploy: bool = True) -> dict:
        data = {"deploy": "true" if deploy else "false"}
        if runtime:
            data["runtime"] = runtime
        if start_command:
            data["start_command"] = start_command
        return self._request(
            "POST", f"/api/v1/sites/{site_id}/source",
            files={"archive": ("source.tar.gz", archive, "application/gzip")},
            data=data, timeout=120.0,
        )

    def push_source_files(self, site_id: str, files: list[dict], *, runtime: str | None = None,
                          start_command: str | None = None, deploy: bool = True) -> dict:
        return self._request("POST", f"/api/v1/sites/{site_id}/source/files", json={
            "files": files, "runtime": runtime, "start_command": start_command, "deploy": deploy,
        }, timeout=120.0)

    def list_source_uploads(self, site_id: str) -> list:
        return self._request("GET", f"/api/v1/sites/{site_id}/source")

    def read_source(self, site_id: str, upload_id: str | None = None, path: str | None = None) -> dict:
        params = {k: v for k, v in {"upload_id": upload_id, "path": path}.items() if v}
        return self._request("GET", f"/api/v1/sites/{site_id}/source/files", params=params)

    def upsert_app(self, workspace_id: str, slug: str, files: list[dict] | None, **kwargs) -> dict:
        """Create-or-update + deploy from files, or from an image (image="repo:tag", files=None)."""
        body = {"files": files, **{k: v for k, v in kwargs.items() if v is not None}}
        return self._request("PUT", f"/api/v1/workspaces/{workspace_id}/apps/{slug}",
                             json=body, timeout=120.0)

    def rollback_site(self, site_id: str, version: int | None = None,
                      deployment_id: str | None = None, restore_env: bool = True) -> dict:
        body = {k: v for k, v in {"version": version, "deployment_id": deployment_id}.items() if v}
        body["restore_env"] = restore_env
        return self._request("POST", f"/api/v1/sites/{site_id}/rollback", json=body)

    def rollback_preview(self, site_id: str, version: int | None = None,
                         restore_env: bool = True) -> dict:
        params: dict = {"restore_env": str(restore_env).lower()}
        if version is not None:
            params["version"] = version
        return self._request("GET", f"/api/v1/sites/{site_id}/rollback/preview", params=params)

    def list_releases(self, site_id: str, limit: int = 30) -> list:
        return self._request("GET", f"/api/v1/sites/{site_id}/releases", params={"limit": limit})

    # Release retention (cleanup policy)
    def get_site_retention(self, site_id: str) -> dict:
        return self._request("GET", f"/api/v1/sites/{site_id}/retention")

    def set_site_retention(self, site_id: str, override: dict | None, replace: bool = False) -> dict:
        return self._request("PUT", f"/api/v1/sites/{site_id}/retention",
                             json={"override": override, "replace": replace})

    def run_site_retention(self, site_id: str, dry_run: bool = False) -> dict:
        return self._request("POST", f"/api/v1/sites/{site_id}/retention/run", json={"dry_run": dry_run})

    def pin_release(self, site_id: str, version: int, pinned: bool = True) -> dict:
        return self._request("POST", f"/api/v1/sites/{site_id}/releases/{version}/pin", json={"pinned": pinned})

    def get_platform_retention(self) -> dict:
        return self._request("GET", "/api/v1/platform/retention")

    def set_platform_retention(self, policy: dict, replace: bool = False) -> dict:
        return self._request("PUT", "/api/v1/platform/retention", json={"policy": policy, "replace": replace})

    def run_platform_retention(self, dry_run: bool = False) -> dict:
        return self._request("POST", "/api/v1/platform/retention/run", json={"dry_run": dry_run})

    # ── Storage ──────────────────────────────────────────────

    def storage_capabilities(self) -> dict:
        return self._request("GET", "/api/v1/storage/capabilities")

    def list_storage(self, workspace_id: str) -> list:
        return self._request("GET", f"/api/v1/workspaces/{workspace_id}/storage")

    def create_storage(self, workspace_id: str | None, body: dict, tenant_id: str | None = None) -> dict:
        if tenant_id:
            return self._request("POST", f"/api/v1/tenants/{tenant_id}/storage", json=body, timeout=60)
        return self._request("POST", f"/api/v1/workspaces/{workspace_id}/storage", json=body, timeout=60)

    def get_storage(self, storage_id: str) -> dict:
        return self._request("GET", f"/api/v1/storage/{storage_id}")

    def update_storage(self, storage_id: str, body: dict) -> dict:
        return self._request("PATCH", f"/api/v1/storage/{storage_id}", json=body, timeout=60)

    def delete_storage(self, storage_id: str, delete_data: bool = False) -> dict:
        return self._request("DELETE", f"/api/v1/storage/{storage_id}",
                             params={"delete_data": "true"} if delete_data else None)

    def check_storage(self, storage_id: str) -> dict:
        return self._request("POST", f"/api/v1/storage/{storage_id}/check", timeout=60)

    def list_mounts(self, site_id: str) -> list:
        return self._request("GET", f"/api/v1/sites/{site_id}/mounts")

    def add_mount(self, site_id: str, body: dict) -> dict:
        return self._request("POST", f"/api/v1/sites/{site_id}/mounts", json=body, timeout=300)

    def remove_mount(self, site_id: str, mount_id: str, restart: bool = False) -> dict:
        return self._request("DELETE", f"/api/v1/sites/{site_id}/mounts/{mount_id}",
                             params={"restart": "true"} if restart else None, timeout=300)

    def exec_in_site(self, site_id: str, command: list[str] | str, *, timeout: int = 30,
                     workdir: str | None = None, user: str | None = None) -> dict:
        body = {"command": command, "timeout": timeout}
        if workdir:
            body["workdir"] = workdir
        if user:
            body["user"] = user
        return self._request("POST", f"/api/v1/sites/{site_id}/exec", json=body,
                             timeout=timeout + 15)

    def resolve_path(self, path: str) -> dict:
        """'tenant[/workspace[/site]]' -> ids, checked against the caller's own scopes."""
        return self._request("GET", "/api/v1/resolve", params={"path": path})

    def list_all_sites(self) -> list:
        return self._request("GET", "/api/v1/sites")

    # ── Registry logins (private image pulls) ───────────────────────────

    @staticmethod
    def _cred_base(workspace_id: str | None, tenant_id: str | None) -> str:
        if bool(workspace_id) == bool(tenant_id):
            raise ValueError("Give exactly one of a workspace or a tenant")
        return (f"/api/v1/workspaces/{workspace_id}/registry-credentials" if workspace_id
                else f"/api/v1/tenants/{tenant_id}/registry-credentials")

    def list_registry_credentials(self, *, workspace_id: str | None = None,
                                  tenant_id: str | None = None) -> list:
        return self._request("GET", self._cred_base(workspace_id, tenant_id))

    def set_registry_credential(self, registry: str, username: str, password: str, *,
                                workspace_id: str | None = None, tenant_id: str | None = None,
                                verify: bool = True) -> dict:
        return self._request("PUT", self._cred_base(workspace_id, tenant_id), json={
            "registry": registry, "username": username, "password": password, "verify": verify,
        }, timeout=60.0)

    def delete_registry_credential(self, registry: str, *, workspace_id: str | None = None,
                                   tenant_id: str | None = None) -> dict:
        return self._request("DELETE", f"{self._cred_base(workspace_id, tenant_id)}/{registry}")

    # ── Jobs (run-once programs) ────────────────────────────────────────

    def create_job(self, workspace_id: str, **body) -> dict:
        wait = int(body.get("wait") or 0)
        return self._request("POST", f"/api/v1/workspaces/{workspace_id}/jobs",
                             json={k: v for k, v in body.items() if v is not None},
                             timeout=120.0 + wait)

    def list_jobs(self, workspace_id: str, limit: int = 20) -> list:
        return self._request("GET", f"/api/v1/workspaces/{workspace_id}/jobs", params={"limit": limit})

    def get_job(self, job_id: str, wait: int = 0) -> dict:
        return self._request("GET", f"/api/v1/jobs/{job_id}", params={"wait": wait},
                             timeout=30.0 + wait)

    def cancel_job(self, job_id: str) -> dict:
        return self._request("POST", f"/api/v1/jobs/{job_id}/cancel")

    # ── Tokens ──────────────────────────────────────────────────────────

    def list_tokens(self) -> list:
        return self._request("GET", "/api/v1/tokens")

    def create_token(self, name: str, scopes: list[dict], expires_at: str | None = None) -> dict:
        body: dict = {"name": name, "scopes": scopes}
        if expires_at:
            body["expires_at"] = expires_at
        return self._request("POST", "/api/v1/tokens", json=body)

    def revoke_token(self, token_id: str) -> dict:
        return self._request("DELETE", f"/api/v1/tokens/{token_id}")

    # ── Waiting helpers ─────────────────────────────────────────────────

    def wait_pipeline(self, run_id: str, timeout: float = 900, interval: float = 2.0,
                      on_update=None) -> dict:
        """Poll a pipeline run until it finishes (or timeout). Returns the last state."""
        deadline = time.monotonic() + timeout
        while True:
            run = self.get_pipeline(run_id)
            if on_update:
                on_update(run)
            if run.get("status") in PIPELINE_TERMINAL or time.monotonic() >= deadline:
                return run
            time.sleep(interval)

    def wait_job(self, job_id: str, timeout: float = 1900) -> dict:
        """Long-poll a job until it finishes (or timeout)."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = int(max(1, min(60, deadline - time.monotonic())))
            job = self.get_job(job_id, wait=remaining)
            if job.get("status") in JOB_TERMINAL or time.monotonic() >= deadline:
                return job

    # ── System ───────────────────────────────────────────────────────────

    def health(self) -> dict:
        return self._request("GET", "/health")

    def engine_info(self) -> dict:
        """Public engine facts (site domain, HTTPS, features). Cached per client."""
        if getattr(self, "_engine_info", None) is None:
            try:
                self._engine_info = self._request("GET", "/api/v1/engine/info")
            except EngineAPIError:
                self._engine_info = {}  # older engine
        return self._engine_info

    def whoami(self) -> dict:
        return self._request("GET", "/api/v1/me")


class EngineAPIError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"API error {status_code}: {detail}")

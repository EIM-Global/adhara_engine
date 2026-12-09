"""Higher-level operations shared by the agent-facing CLI commands and the MCP server.

Everything here accepts the references a human or an AI naturally has:
  site:      "tenant/workspace/site" or a site UUID
  workspace: "tenant/workspace" or a workspace UUID
"""

from __future__ import annotations

import base64
import uuid
from pathlib import Path

from adhara_engine_cli.client import EngineClient
from adhara_engine_cli.packing import collect
from adhara_engine_cli.resolve import resolve_site, resolve_workspace


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def site_ref(client: EngineClient, ref: str) -> dict:
    ref = ref.strip()
    if _is_uuid(ref):
        return client.get_site(ref)
    return resolve_site(client, ref)


def workspace_ref(client: EngineClient, ref: str) -> dict:
    ref = ref.strip()
    if _is_uuid(ref):
        return client.get_workspace(ref)
    return resolve_workspace(client, ref)


def site_path(client: EngineClient, site: dict) -> str:
    """Best-effort 'tenant/workspace/site' for a site dict."""
    try:
        for row in client.list_all_sites():
            if row["id"] == str(site["id"]):
                return f"{row['tenant_slug']}/{row['workspace_slug']}/{row['slug']}"
    except Exception:
        pass
    return str(site.get("id"))


def site_url(path: str, client: EngineClient | None = None) -> str | None:
    """Public URL of tenant/workspace/site, using the engine's platform domain."""
    parts = path.split("/")
    if len(parts) != 3:
        return None
    tenant, ws, slug = parts
    info = client.engine_info() if client else {}
    domain = info.get("platform_domain") or "localhost"
    scheme = "https" if info.get("sites_https") else "http"
    return f"{scheme}://{slug}.{ws}.{tenant}.{domain}"


def files_from_dir(directory: str | Path) -> list[dict]:
    """Read a directory into the JSON file list the API accepts (utf-8 or base64)."""
    out = []
    for rel, full in collect(directory):
        raw = full.read_bytes()
        entry: dict = {"path": rel}
        try:
            entry["content"] = raw.decode("utf-8")
        except UnicodeDecodeError:
            entry["content"] = base64.b64encode(raw).decode()
            entry["encoding"] = "base64"
        if full.stat().st_mode & 0o111:
            entry["executable"] = True
        out.append(entry)
    return out


def summarize_pipeline(run: dict, log_tail: int = 40) -> dict:
    """Compact view of a pipeline run: status per stage plus logs of any failed stage."""
    stages = []
    for st in sorted(run.get("stages") or [], key=lambda s: s.get("order", 0)):
        item = {"name": st["name"], "status": st["status"]}
        if st.get("duration_ms") is not None:
            item["duration_ms"] = st["duration_ms"]
        if st["status"] == "failed":
            item["error"] = st.get("error")
            logs = (st.get("logs") or "").splitlines()
            item["logs_tail"] = "\n".join(logs[-log_tail:])
        stages.append(item)
    return {
        "pipeline_run_id": run.get("id"),
        "status": run.get("status"),
        "trigger": run.get("trigger"),
        "git_ref": run.get("git_ref"),
        "image_ref": run.get("image_ref"),
        "deployment_id": run.get("deployment_id"),
        "stages": stages,
    }


def split_env(pairs: list[str] | None) -> dict[str, str]:
    env: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ValueError(f"Expected KEY=VALUE, got '{pair}'")
        k, v = pair.split("=", 1)
        env[k] = v
    return env

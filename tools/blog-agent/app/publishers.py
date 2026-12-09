"""Where finished posts go. Pick with PUBLISHER=file|webhook|adhara_web.

Every publisher receives the same payload (see `build_payload`) so a new destination
is one small class. The Adhara Web contract is an ASSUMPTION until its blog API is
published: adjust `AdharaWebPublisher` (path, auth headers, response fields) then."""
from __future__ import annotations

import hashlib
import hmac
import json
import time

import httpx
import markdown as md

from .config import Settings


class PublishError(Exception):
    pass


def render_html(body_md: str) -> str:
    return md.markdown(body_md, extensions=["extra", "sane_lists"])


def build_payload(draft: dict, status: str = "published") -> dict:
    return {
        "title": draft["title"],
        "slug": draft["slug"],
        "excerpt": draft.get("excerpt") or "",
        "meta_description": draft.get("meta_description") or "",
        "tags": draft.get("tags") or [],
        "author": draft.get("author") or "",
        "content_markdown": draft.get("body_markdown") or "",
        "content_html": render_html(draft.get("body_markdown") or ""),
        "sources": draft.get("sources") or [],
        "status": status,
        "source": "adhara-blog-agent",
        "draft_id": draft["id"],
        "revision": draft.get("revision", 1),
    }


class Publisher:
    name = "base"

    def publish(self, draft: dict) -> dict:  # returns {"url", "external_id", ...}
        raise NotImplementedError

    def describe(self) -> dict:
        return {"publisher": self.name}


class FilePublisher(Publisher):
    """Writes Markdown with front matter to DATA_DIR/published (default, no setup)."""
    name = "file"

    def __init__(self, settings: Settings):
        self.dir = settings.data_dir / "published"
        self.public_url = settings.public_url.rstrip("/")

    def publish(self, draft: dict) -> dict:
        p = build_payload(draft)
        self.dir.mkdir(parents=True, exist_ok=True)
        front = {k: p[k] for k in ("title", "slug", "excerpt", "meta_description", "tags", "author")}
        front["date"] = time.strftime("%Y-%m-%d")
        text = "---\n" + "\n".join(f"{k}: {json.dumps(v)}" for k, v in front.items()) + "\n---\n\n"
        path = self.dir / f"{p['slug']}.md"
        path.write_text(text + p["content_markdown"] + "\n")
        url = f"{self.public_url}/published/{p['slug']}" if self.public_url else f"/published/{p['slug']}"
        return {"url": url, "external_id": p["slug"], "path": str(path)}

    def describe(self) -> dict:
        return {"publisher": self.name, "directory": str(self.dir)}


class WebhookPublisher(Publisher):
    """POSTs the payload as JSON to any endpoint (Zapier, n8n, a CMS bridge...)."""
    name = "webhook"

    def __init__(self, settings: Settings):
        if not settings.webhook_url:
            raise PublishError("PUBLISH_WEBHOOK_URL is not set")
        self.url, self.token, self.secret = settings.webhook_url, settings.webhook_token, settings.webhook_secret

    def publish(self, draft: dict) -> dict:
        body = json.dumps(build_payload(draft)).encode()
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.secret:  # receivers verify: HMAC-SHA256(secret, f"{timestamp}.{body}")
            ts = str(int(time.time()))
            sig = hmac.new(self.secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
            headers["X-Adhara-Timestamp"] = ts
            headers["X-Adhara-Signature"] = f"sha256={sig}"
        try:
            r = httpx.post(self.url, content=body, headers=headers, timeout=30)
        except httpx.HTTPError as e:
            raise PublishError(f"webhook unreachable: {e}") from e
        if r.status_code >= 400:
            raise PublishError(f"webhook returned {r.status_code}: {r.text[:300]}")
        data = _json_or_empty(r)
        return {"url": data.get("url"), "external_id": data.get("id"), "status_code": r.status_code}

    def describe(self) -> dict:
        return {"publisher": self.name, "url": self.url, "signed": bool(self.secret)}


class AdharaWebPublisher(Publisher):
    """Creates (or updates) a post on Adhara Web (adharaweb.com).

    ASSUMED CONTRACT, to confirm against the real API:
      POST {ADHARA_API_URL}{ADHARA_POSTS_PATH}            create → {id, url}
      PUT  {ADHARA_API_URL}{ADHARA_POSTS_PATH}/{id}       update (re-publish)
      Authorization: Bearer {ADHARA_API_KEY}; X-Workspace-Id: {ADHARA_WORKSPACE_ID}
    The engine injects ADHARA_API_URL for workspaces linked to Adhara Web."""
    name = "adhara_web"

    def __init__(self, settings: Settings):
        if not settings.adhara_api_url:
            raise PublishError("ADHARA_API_URL is not set (link the workspace to Adhara Web, "
                               "or set it as an env var)")
        self.base = settings.adhara_api_url + settings.adhara_posts_path
        self.key, self.workspace = settings.adhara_api_key, settings.adhara_workspace_id

    def publish(self, draft: dict) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        if self.workspace:
            headers["X-Workspace-Id"] = self.workspace
        prior = (draft.get("publish_result") or {}).get("external_id")
        try:
            if prior:
                r = httpx.put(f"{self.base}/{prior}", json=build_payload(draft), headers=headers, timeout=30)
            else:
                r = httpx.post(self.base, json=build_payload(draft), headers=headers, timeout=30)
        except httpx.HTTPError as e:
            raise PublishError(f"Adhara Web unreachable: {e}") from e
        if r.status_code >= 400:
            raise PublishError(f"Adhara Web returned {r.status_code}: {r.text[:300]}")
        data = _json_or_empty(r)
        post = data.get("post", data)
        return {"url": post.get("url") or post.get("public_url"),
                "external_id": post.get("id") or prior, "status_code": r.status_code}

    def describe(self) -> dict:
        return {"publisher": self.name, "endpoint": self.base, "workspace": self.workspace or None}


def _json_or_empty(r: httpx.Response) -> dict:
    try:
        data = r.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def get_publisher(settings: Settings) -> Publisher:
    kind = settings.publisher
    if kind == "webhook":
        return WebhookPublisher(settings)
    if kind == "adhara_web":
        return AdharaWebPublisher(settings)
    if kind == "file":
        return FilePublisher(settings)
    raise PublishError(f"unknown PUBLISHER '{kind}' (use file, webhook or adhara_web)")

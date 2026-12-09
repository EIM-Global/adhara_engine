"""Settings, all from environment variables (the engine injects them per site)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    # Storage: mount a persistent volume here (engine: Storage tab → mount at /data).
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", "/data")))

    # Access: when set, every /api and /mcp request needs "Authorization: Bearer <key>".
    api_key: str = field(default_factory=lambda: os.environ.get("AGENT_API_KEY", ""))

    # Model
    model: str = field(default_factory=lambda: os.environ.get("ANTHROPIC_MODEL", "claude-opus-5-5"))
    effort: str = field(default_factory=lambda: os.environ.get("AGENT_EFFORT", "high"))
    max_tokens: int = field(default_factory=lambda: _int("AGENT_MAX_TOKENS", 32000))
    max_turns: int = field(default_factory=lambda: _int("AGENT_MAX_TURNS", 14))
    # Without an Anthropic key the agent runs a scripted demo writer (no AI) so the
    # container can still be deployed and tried end to end.
    demo_mode: bool = field(default_factory=lambda: _bool(
        "DEMO_MODE", not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))))

    # Research
    web_research: bool = field(default_factory=lambda: _bool("WEB_RESEARCH", True))
    web_search_max_uses: int = field(default_factory=lambda: _int("WEB_SEARCH_MAX_USES", 6))
    allowed_domains: list[str] = field(default_factory=lambda: [
        d.strip() for d in os.environ.get("WEB_RESEARCH_DOMAINS", "").split(",") if d.strip()])

    # Knowledge base: built-in store, plus an optional external search API.
    kb_http_url: str = field(default_factory=lambda: os.environ.get("KB_HTTP_URL", "").rstrip("/"))
    kb_http_token: str = field(default_factory=lambda: os.environ.get("KB_HTTP_TOKEN", ""))

    # Publishing: file | webhook | adhara_web
    publisher: str = field(default_factory=lambda: os.environ.get("PUBLISHER", "") or (
        "adhara_web" if os.environ.get("ADHARA_API_URL") else "file"))
    auto_publish_default: bool = field(default_factory=lambda: _bool("AUTO_PUBLISH", False))
    webhook_url: str = field(default_factory=lambda: os.environ.get("PUBLISH_WEBHOOK_URL", ""))
    webhook_token: str = field(default_factory=lambda: os.environ.get("PUBLISH_WEBHOOK_TOKEN", ""))
    webhook_secret: str = field(default_factory=lambda: os.environ.get("PUBLISH_WEBHOOK_SECRET", ""))
    adhara_api_url: str = field(default_factory=lambda: os.environ.get("ADHARA_API_URL", "").rstrip("/"))
    adhara_api_key: str = field(default_factory=lambda: os.environ.get("ADHARA_API_KEY", ""))
    adhara_workspace_id: str = field(default_factory=lambda: os.environ.get("ADHARA_WORKSPACE_ID", ""))
    adhara_posts_path: str = field(default_factory=lambda: os.environ.get("ADHARA_POSTS_PATH", "/api/v1/blog/posts"))
    public_url: str = field(default_factory=lambda: os.environ.get("ADHARA_PUBLIC_URL", ""))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "blog-agent.db"


settings = Settings()

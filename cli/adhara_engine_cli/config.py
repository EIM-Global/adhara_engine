"""Saved CLI configuration (engine URL + token) in ~/.config/adhara-engine/config.json.

Resolution order for both values: command-line flag > environment variable
(ADHARA_ENGINE_URL / ADHARA_ENGINE_TOKEN) > saved config > default URL.
The MCP server and the CLI share this, so `adhara-engine login` once is enough.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_URL = "http://localhost:8000"


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(Path.home(), ".config")
    return Path(base) / "adhara-engine" / "config.json"


def load() -> dict:
    try:
        return json.loads(config_path().read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(url: str, token: str | None) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"url": url.rstrip("/")}
    if token:
        data["token"] = token
    # Create with 0600 so the token is never world-readable, even briefly.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=2)
    os.chmod(path, 0o600)
    return path


def resolve(url: str | None = None, token: str | None = None) -> tuple[str, str | None]:
    saved = load()
    final_url = url or os.environ.get("ADHARA_ENGINE_URL") or saved.get("url") or DEFAULT_URL
    final_token = token or os.environ.get("ADHARA_ENGINE_TOKEN") or saved.get("token")
    return final_url.rstrip("/"), final_token or None

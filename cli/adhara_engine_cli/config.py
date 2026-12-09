"""Saved CLI configuration in ~/.config/adhara-engine/config.json (mode 0600).

Holds named profiles, each an engine URL + API token + optional default
workspace, plus which profile is current:

    {"current": "default",
     "profiles": {"default": {"url": "https://engine.example.com", "token": "ae_live_...",
                              "workspace": "acme/tools"},
                  "admin":   {"url": "...", "token": "..."}}}

Resolution for URL and token: command-line flag > environment variable
(ADHARA_ENGINE_URL / ADHARA_ENGINE_TOKEN) > selected profile > localhost.
The profile is chosen by --profile, then ADHARA_ENGINE_PROFILE, then "current".
The CLI and the MCP server share this file, so `adhara-engine setup` (or
`login`) once is enough. Old flat {"url", "token"} files load as "default".
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_URL = "http://localhost:8000"
DEFAULT_PROFILE = "default"

_selected: str | None = None  # set by the global --profile option


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(Path.home(), ".config")
    return Path(base) / "adhara-engine" / "config.json"


def load() -> dict:
    """Whole config, normalized to {"current": str, "profiles": {...}}."""
    try:
        raw = json.loads(config_path().read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        raw = {}
    if "profiles" not in raw:  # legacy flat file
        flat = {k: raw[k] for k in ("url", "token", "workspace") if raw.get(k)}
        raw = {"current": DEFAULT_PROFILE, "profiles": {DEFAULT_PROFILE: flat} if flat else {}}
    raw.setdefault("current", DEFAULT_PROFILE)
    return raw


def _write(data: dict) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Create with 0600 so tokens are never world-readable, even briefly.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=2)
    os.chmod(path, 0o600)
    return path


def select_profile(name: str | None) -> None:
    global _selected
    _selected = name or None


def active_profile_name() -> str:
    return _selected or os.environ.get("ADHARA_ENGINE_PROFILE") or load()["current"] or DEFAULT_PROFILE


def get_profile(name: str | None = None) -> dict:
    return dict(load()["profiles"].get(name or active_profile_name(), {}))


def save_profile(name: str, url: str, token: str | None, *, workspace: str | None = None,
                 make_current: bool = False) -> Path:
    data = load()
    prof = dict(data["profiles"].get(name, {}))
    prof["url"] = url.rstrip("/")
    if token:
        prof["token"] = token
    else:
        prof.pop("token", None)
    if workspace is not None:
        prof["workspace"] = workspace
    data["profiles"][name] = prof
    if make_current or len(data["profiles"]) == 1:
        data["current"] = name
    return _write(data)


def use_profile(name: str) -> Path:
    data = load()
    if name not in data["profiles"]:
        raise ValueError(f"No profile '{name}'. Profiles: {', '.join(data['profiles']) or 'none'}")
    data["current"] = name
    return _write(data)


def remove_profile(name: str) -> Path:
    data = load()
    data["profiles"].pop(name, None)
    if data["current"] == name:
        data["current"] = next(iter(data["profiles"]), DEFAULT_PROFILE)
    return _write(data)


def save(url: str, token: str | None) -> Path:
    """Save URL + token into the active profile (used by `login`)."""
    return save_profile(active_profile_name(), url, token)


def default_workspace() -> str | None:
    return os.environ.get("ADHARA_ENGINE_WORKSPACE") or get_profile().get("workspace")


def resolve(url: str | None = None, token: str | None = None) -> tuple[str, str | None]:
    prof = get_profile()
    final_url = url or os.environ.get("ADHARA_ENGINE_URL") or prof.get("url") or DEFAULT_URL
    final_token = token or os.environ.get("ADHARA_ENGINE_TOKEN") or prof.get("token")
    return final_url.rstrip("/"), final_token or None

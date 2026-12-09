"""The MCP server builds and registers its tools (no engine needed)."""

import asyncio

import pytest

from adhara_engine_cli import config
from adhara_engine_cli.mcp_server import build_server


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config.select_profile(None)
    yield
    config.select_profile(None)


def _tools(read_only: bool) -> set[str]:
    server = build_server("http://engine.invalid", "ae_test", read_only=read_only)
    return {t.name for t in asyncio.run(server.list_tools())}


def test_all_tools_register():
    names = _tools(read_only=False)
    for name in ("list_releases", "rollback_site", "get_cleanup_policy", "set_cleanup_policy",
                 "cleanup_releases", "pin_release", "deploy_app"):
        assert name in names


def test_read_only_server_hides_changes():
    names = _tools(read_only=True)
    assert {"list_releases", "get_cleanup_policy", "list_sites"} <= names
    assert not {"rollback_site", "cleanup_releases", "set_cleanup_policy", "pin_release"} & names

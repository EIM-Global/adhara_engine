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
                 "cleanup_releases", "pin_release", "deploy_app", "list_storage", "add_storage",
                 "update_storage", "check_storage", "remove_storage", "list_mounts", "mount_storage",
                 "unmount_storage"):
        assert name in names


def test_read_only_server_hides_changes():
    names = _tools(read_only=True)
    assert {"list_releases", "get_cleanup_policy", "list_sites", "list_storage", "list_mounts",
            "check_storage"} <= names
    assert not {"rollback_site", "cleanup_releases", "set_cleanup_policy", "pin_release", "add_storage",
                "mount_storage", "unmount_storage", "remove_storage"} & names


def test_storage_helpers():
    from adhara_engine_cli.commands_storage import connection_body, find_mount

    assert connection_body("s3", bucket="b", region="eu", access_key_id="AK", secret_access_key="SK") == {
        "config": {"bucket": "b", "region": "eu"},
        "credentials": {"access_key_id": "AK", "secret_access_key": "SK"},
    }
    assert connection_body("s3", host_credentials=True) == {"config": {}, "credentials": {}}
    assert connection_body("volume") == {"config": {}}
    mounts = [
        {"id": "1", "mount_path": "/data", "env_prefix": "STORAGE_DATA", "storage": {"name": "data"}},
        {"id": "2", "mount_path": None, "env_prefix": "MEDIA", "storage": {"name": "media"}},
    ]
    assert find_mount(mounts, "/data")["id"] == "1"
    assert find_mount(mounts, "MEDIA")["id"] == "2"
    assert find_mount(mounts, "media")["id"] == "2"
    with pytest.raises(ValueError):
        find_mount(mounts, "/nope")

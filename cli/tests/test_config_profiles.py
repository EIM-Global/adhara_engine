"""CLI config profiles: legacy files, selection, env overrides, file mode."""

import json
import os
import stat

import pytest

from adhara_engine_cli import config


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for var in ("ADHARA_ENGINE_URL", "ADHARA_ENGINE_TOKEN", "ADHARA_ENGINE_PROFILE",
                "ADHARA_ENGINE_WORKSPACE"):
        monkeypatch.delenv(var, raising=False)
    config.select_profile(None)
    yield
    config.select_profile(None)


def test_defaults_when_no_file():
    assert config.resolve() == (config.DEFAULT_URL, None)
    assert config.default_workspace() is None


def test_legacy_flat_file_loads_as_default():
    path = config.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"url": "http://old:8000/", "token": "ae_old"}))
    assert config.resolve() == ("http://old:8000", "ae_old")
    assert config.active_profile_name() == "default"


def test_profiles_selection_and_precedence(monkeypatch):
    config.save_profile("ai", "https://e.example.com/", "ae_ai", workspace="acme/tools")
    config.save_profile("admin", "https://e.example.com", "ae_admin")
    # first profile saved becomes current; later ones don't unless asked
    assert config.active_profile_name() == "ai"
    assert config.resolve() == ("https://e.example.com", "ae_ai")
    assert config.default_workspace() == "acme/tools"

    config.select_profile("admin")                       # --profile
    assert config.resolve()[1] == "ae_admin"
    assert config.default_workspace() is None
    config.select_profile(None)

    monkeypatch.setenv("ADHARA_ENGINE_PROFILE", "admin")  # env selection
    assert config.resolve()[1] == "ae_admin"
    monkeypatch.setenv("ADHARA_ENGINE_TOKEN", "ae_env")   # env token beats profile
    assert config.resolve()[1] == "ae_env"
    assert config.resolve(token="ae_flag")[1] == "ae_flag"
    monkeypatch.setenv("ADHARA_ENGINE_WORKSPACE", "x/y")
    assert config.default_workspace() == "x/y"


def test_use_and_remove_profile():
    config.save_profile("a", "http://a", "t1")
    config.save_profile("b", "http://b", "t2", make_current=True)
    assert config.active_profile_name() == "b"
    config.use_profile("a")
    assert config.active_profile_name() == "a"
    with pytest.raises(ValueError):
        config.use_profile("missing")
    config.remove_profile("a")
    assert config.active_profile_name() == "b"


def test_file_is_private():
    path = config.save_profile("p", "http://x", "secret")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

"""Release snapshots, rollback config and the deploy health gate."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.services import health_probe, releases


def _site(**kw):
    base = dict(container_port=3000, health_check_path="/health", runtime_env={"A": "1", "B": "2"})
    base.update(kw)
    return SimpleNamespace(**base)


class _DB:
    def __init__(self, *rows):
        self.rows = {r.id: r for r in rows}

    def get(self, _model, key):
        return self.rows.get(key)


def test_env_diff_lists_names_only():
    d = releases.env_diff({"A": "1", "B": "2", "C": "3"}, {"A": "1", "B": "changed", "D": "4"})
    assert d == {"added": ["D"], "removed": ["C"], "changed": ["B"]}
    assert releases.env_diff(None, None) == {"added": [], "removed": [], "changed": []}


def test_snapshot_copies_env():
    site = _site()
    snap = releases.snapshot(releases.site_config(site))
    site.runtime_env["A"] = "mutated"
    assert snap["runtime_env"] == {"A": "1", "B": "2"}


def test_build_run_uses_site_config():
    run = SimpleNamespace(trigger="git_push", options=None, image_ref=None)
    cfg, target = releases.config_for_run(_DB(), _site(), run)
    assert target is None and cfg["container_port"] == 3000 and cfg["runtime_env"]["B"] == "2"


def _rollback(restore_env=True):
    target = SimpleNamespace(
        id=uuid.uuid4(), container_port=8080, image_tag="app:old",
        config_snapshot={"container_port": 8080, "health_check_path": "/", "runtime_env": {"A": "old"}},
    )
    run = SimpleNamespace(trigger="rollback", image_ref="app:old",
                          options={"target_deployment_id": str(target.id), "restore_env": restore_env})
    return _DB(target), target, run


def test_rollback_restores_target_config_and_env():
    db, target, run = _rollback()
    cfg, got = releases.config_for_run(db, _site(), run)
    assert got is target
    assert cfg == {"container_port": 8080, "health_check_path": "/", "runtime_env": {"A": "old"}}


def test_rollback_can_keep_current_env():
    db, _, run = _rollback(restore_env=False)
    cfg, _ = releases.config_for_run(db, _site(), run)
    assert cfg["container_port"] == 8080
    assert cfg["runtime_env"] == {"A": "1", "B": "2"}


def test_rollback_without_snapshot_keeps_site_config_but_target_port():
    db, target, run = _rollback()
    target.config_snapshot = None
    cfg, _ = releases.config_for_run(db, _site(), run)
    assert cfg["container_port"] == 8080 and cfg["runtime_env"] == {"A": "1", "B": "2"}


def test_apply_config():
    site = _site()
    releases.apply_config(site, {"container_port": 1, "health_check_path": "/x", "runtime_env": {"Z": "9"}})
    assert (site.container_port, site.health_check_path, site.runtime_env) == (1, "/x", {"Z": "9"})


def test_candidate_urls_order():
    urls = health_probe.candidate_urls("health", container_port=80, host_port=4001,
                                       container_ip="172.18.0.5", container_name="ae-a-b-c")
    assert urls == ["http://172.18.0.5:80/health", "http://ae-a-b-c:80/health", "http://localhost:4001/health"]
    assert health_probe.candidate_urls(None, container_port=None, host_port=None) == []


class _Container:
    name = "ae-x"

    def __init__(self, states):
        self.states = list(states)
        self.attrs = {}

    def reload(self):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        self.attrs = {"State": state, "NetworkSettings": {"Networks": {}}}


def _wait(container, monkeypatch, responses, timeout=5):
    seq = list(responses)

    async def fake_probe(urls, timeout=3.0):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(health_probe, "probe", fake_probe)
    monkeypatch.setattr(health_probe.asyncio, "sleep", no_sleep)
    return asyncio.run(health_probe.wait_until_healthy(
        container, container_port=80, host_port=None, path="/", timeout=timeout))


def test_healthy_on_any_non_5xx(monkeypatch):
    c = _Container([{"Status": "running"}])
    ok, reason = _wait(c, monkeypatch, [(None, None, "refused"), (503, "u", None), (404, "u", None)])
    assert ok and "404" in reason


def test_unhealthy_when_container_exits(monkeypatch):
    c = _Container([{"Status": "running"}, {"Status": "exited", "ExitCode": 3}])
    ok, reason = _wait(c, monkeypatch, [(None, None, "refused")])
    assert not ok and "exit code 3" in reason


def test_unhealthy_after_timeout(monkeypatch):
    c = _Container([{"Status": "running"}])
    ok, reason = _wait(c, monkeypatch, [(500, "http://ae-x:80/", None)], timeout=0.05)
    assert not ok and "HTTP 500" in reason


@pytest.mark.parametrize("states,expected", [
    ([{"Status": "running"}], True),
    ([{"Status": "running"}, {"Status": "exited", "ExitCode": 1}], False),
])
def test_disabled_health_check_only_checks_it_stays_up(monkeypatch, states, expected):
    ok, _ = _wait(_Container(states), monkeypatch, [(None, None, "x")], timeout=0)
    assert ok is expected

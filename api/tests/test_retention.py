"""Release retention: which releases a policy keeps, and why."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.services import retention

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def rel(version, *, hours_ago=0.0, days_ago=0.0, status="rolled_back", image=True, pinned=False, pruned=False):
    return SimpleNamespace(
        id=uuid.uuid4(), version=version, status=status,
        image_tag=f"ae-app:{version}" if image else None, pinned=pinned,
        pruned_at=NOW if pruned else None,
        deployed_at=NOW - timedelta(days=days_ago, hours=hours_ago), created_at=None,
    )


def policy(**kw):
    p = {**retention.DEFAULTS, "keep_last": 1, "keep_daily": 0, "keep_weekly": 0, "keep_monthly": 0}
    p.update(kw)
    return p


def decide(releases, live, **kw):
    out = retention.plan(releases, live.id if live else None, policy(**kw), NOW)
    return {d.release.version: d for d in out}


def kept(decisions):
    return sorted(v for v, d in decisions.items() if d.keep)


def test_keep_last_counts_live_and_skips_failed():
    rs = [rel(v, hours_ago=10 - v) for v in range(1, 7)]
    rs[3].status = "failed"           # v4
    rs[5].status = "live"             # v6
    d = decide(rs, rs[5], keep_last=3)
    assert kept(d) == [3, 5, 6]
    assert d[6].reasons[:1] == ["live"] and "last 3" in d[5].reasons
    assert d[4].reasons == ["failed"] and d[4].to_clean
    assert d[1].reasons == ["outside policy"]


def test_live_pinned_in_progress_and_imageless_always_kept():
    rs = [rel(1, days_ago=400, pinned=True), rel(2, days_ago=300, status="deploying"),
          rel(3, days_ago=200, image=False), rel(4, days_ago=100), rel(5, status="live")]
    d = decide(rs, rs[4], keep_last=1, max_age_days=30)
    assert kept(d) == [1, 2, 5]
    assert "pinned" in d[1].reasons and "deploying" in d[2].reasons
    assert d[3].reasons == ["nothing stored"] and not d[3].to_clean
    assert d[4].reasons == ["older than 30 days"]


def test_daily_spacing_keeps_newest_per_day():
    # three releases a day for five days, newest first by version
    rs, v = [], 0
    for day in range(4, -1, -1):
        for h in (9, 6, 3):  # 03:00, 06:00, 09:00 UTC
            v += 1
            rs.append(rel(v, days_ago=day, hours_ago=h))
    rs[-1].status = "live"
    d = decide(rs, rs[-1], keep_last=1, keep_daily=3)
    daily = sorted(v for v, x in d.items() if "daily" in x.reasons)
    # newest of each of the 3 most recent days
    assert daily == [9, 12, 15]
    assert len(kept(d)) == 3


def test_weekly_and_monthly_spacing():
    rs = [rel(v, days_ago=(40 - v) * 3) for v in range(1, 41)]  # every 3 days for ~4 months
    rs[-1].status = "live"
    d = decide(rs, rs[-1], keep_weekly=4, keep_monthly=3)
    weekly = [v for v, x in d.items() if "weekly" in x.reasons]
    monthly = [v for v, x in d.items() if "monthly" in x.reasons]
    assert len(weekly) == 4 and len(monthly) == 3
    assert 40 in weekly and 40 in monthly          # newest is in every bucket
    assert len(kept(d)) < 40


def test_keep_within_days_and_max_age_cap():
    rs = [rel(v, days_ago=20 - v) for v in range(1, 21)]  # one a day
    rs[-1].status = "live"
    d = decide(rs, rs[-1], keep_within_days=5)
    assert kept(d) == list(range(15, 21))
    d = decide(rs, rs[-1], keep_daily=30, max_age_days=10)
    assert kept(d) == list(range(10, 21))
    assert d[3].reasons == ["older than 10 days"]


def test_max_age_does_not_override_keep_last():
    rs = [rel(1, days_ago=100), rel(2, days_ago=90, status="live")]
    d = decide(rs, rs[1], keep_last=2, max_age_days=7)
    assert kept(d) == [1, 2]


def test_policy_off_keeps_everything_but_failed_still_marked():
    rs = [rel(1, days_ago=100), rel(2, status="failed"), rel(3, status="live")]
    d = decide(rs, rs[2], enabled=False)
    assert kept(d) == [1, 2, 3]  # failed v2 still has an image
    assert "cleanup off" in d[1].reasons


def test_already_cleaned_not_counted_or_recleaned():
    rs = [rel(1, days_ago=3, pruned=True), rel(2, days_ago=2), rel(3, status="live")]
    d = decide(rs, rs[2], keep_last=2)
    assert d[1].reasons == ["cleaned up"] and not d[1].to_clean
    assert kept(d) == [2, 3]


@pytest.mark.parametrize("bad", [
    {"keep_last": 0}, {"keep_daily": -1}, {"keep_weekly": "4"}, {"enabled": "yes"},
    {"keep_last": True}, {"nope": 1}, {"max_age_days": 99999},
])
def test_validate_rejects(bad):
    with pytest.raises(ValueError):
        retention.validate(bad)


def test_validate_accepts_partial():
    assert retention.validate({"keep_last": 5, "enabled": False}) == {"keep_last": 5, "enabled": False}


def test_effective_policy_layers(monkeypatch):
    monkeypatch.setattr(retention, "platform_overrides", lambda db: {"keep_last": 20, "keep_daily": 0})
    site = SimpleNamespace(retention_policy={"keep_last": 3})
    policy, sources = retention.effective_policy(None, site)
    assert policy["keep_last"] == 3 and sources["keep_last"] == "site"
    assert policy["keep_daily"] == 0 and sources["keep_daily"] == "platform"
    assert policy["keep_weekly"] == 4 and sources["keep_weekly"] == "default"


def test_split_registry_ref():
    assert retention._split_registry_ref("localhost:5000/ae-app@sha256:abc") == ("localhost:5000", "ae-app", "sha256:abc")
    assert retention._split_registry_ref("localhost:5000/ae-app:v1") == ("localhost:5000", "ae-app", "v1")
    assert retention._split_registry_ref("ghcr.io/acme/app:v1") is None
    assert retention._split_registry_ref("ae-app:v1") is None

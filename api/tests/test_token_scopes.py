"""API token scopes must be limited to their resource (and its children)."""

import uuid

from app.core.authorize import _token_scope_permissions
from app.core.permissions import Permission

SITE, OTHER_SITE, WS, TENANT = (uuid.uuid4() for _ in range(4))
CHAIN = [("site", SITE), ("workspace", WS), ("tenant", TENANT), ("platform", None)]
OTHER_CHAIN = [("site", OTHER_SITE), ("workspace", WS), ("tenant", TENANT), ("platform", None)]


def scope(rtype, rid, *perms):
    return {"resource_type": rtype, "resource_id": str(rid) if rid else rid, "permissions": list(perms)}


def test_site_scope_applies_only_to_that_site():
    s = [scope("site", SITE, "site:deploy")]
    assert _token_scope_permissions(s, CHAIN) == {Permission.SITE_DEPLOY}
    assert _token_scope_permissions(s, OTHER_CHAIN) == set()


def test_parent_scope_covers_children():
    s = [scope("workspace", WS, "site:view")]
    assert _token_scope_permissions(s, OTHER_CHAIN) == {Permission.SITE_VIEW}


def test_wildcards():
    assert _token_scope_permissions([scope("platform", "*", "*")], CHAIN) is None
    assert _token_scope_permissions([scope("site", SITE, "*")], OTHER_CHAIN) == set()
    assert _token_scope_permissions([scope("site", "*", "site:view")], OTHER_CHAIN) == {Permission.SITE_VIEW}
    assert _token_scope_permissions(["site:logs"], OTHER_CHAIN) == {Permission.SITE_LOGS}

"""Validation of platform settings saved from the web UI."""

import pytest
from fastapi import HTTPException

from app.routers.platform import _clean


@pytest.mark.parametrize("value,expected", [
    ("Apps.Example.COM.", "apps.example.com"),
    ("203.0.113.7.sslip.io", "203.0.113.7.sslip.io"),
    ("", "localhost"),
    ("localhost", "localhost"),
])
def test_platform_domain_normalized(value, expected):
    assert _clean("platform_domain", value) == expected


@pytest.mark.parametrize("value", ["bad_domain!", "-x.com", "a..b", "x" * 64 + ".com"])
def test_platform_domain_rejected(value):
    with pytest.raises(HTTPException):
        _clean("platform_domain", value)


def test_public_ip():
    assert _clean("engine_public_ip", " 203.0.113.7 ") == "203.0.113.7"
    assert _clean("engine_public_ip", "") == ""
    with pytest.raises(HTTPException):
        _clean("engine_public_ip", "not-an-ip")


def test_sites_https_and_registry():
    assert _clean("sites_https", True) == "true"
    assert _clean("sites_https", False) == "false"
    assert _clean("registry_host", "Registry.Example.com:5000") == "registry.example.com:5000"
    with pytest.raises(HTTPException):
        _clean("registry_host", "https://registry")

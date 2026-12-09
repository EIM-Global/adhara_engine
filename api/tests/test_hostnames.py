"""Site hostnames follow PLATFORM_DOMAIN / SITES_HTTPS."""

import pytest

from app.core import hostnames
from app.core.config import settings


@pytest.fixture
def domain(monkeypatch):
    saved: dict = {}
    monkeypatch.setattr(hostnames, "overrides", lambda: saved)

    def set_(value, https=False):
        monkeypatch.setattr(settings, "platform_domain", value)
        monkeypatch.setattr(settings, "sites_https", https)
    return set_


def test_localhost_default(domain):
    domain("localhost", https=True)  # https is ignored on localhost
    assert hostnames.site_hostname("app", "tools", "acme") == "app.tools.acme.localhost"
    assert hostnames.site_url("app", "tools", "acme") == "http://app.tools.acme.localhost"


def test_sslip_domain(domain):
    domain("203.0.113.7.sslip.io")
    assert hostnames.site_url("app", "tools", "acme") == "http://app.tools.acme.203.0.113.7.sslip.io"


def test_custom_domain_https_and_normalization(domain):
    domain(" Apps.Example.COM. ", https=True)
    assert hostnames.platform_domain() == "apps.example.com"
    assert hostnames.https_enabled()
    assert hostnames.site_url("app", "tools", "acme") == "https://app.tools.acme.apps.example.com"


def test_empty_falls_back_to_localhost(domain):
    domain("")
    assert hostnames.platform_domain() == "localhost"


def test_saved_settings_override_env(monkeypatch):
    monkeypatch.setattr(settings, "platform_domain", "localhost")
    monkeypatch.setattr(settings, "sites_https", False)
    monkeypatch.setattr(hostnames, "overrides",
                        lambda: {"platform_domain": "apps.example.com", "sites_https": "true"})
    assert hostnames.site_url("a", "b", "c") == "https://a.b.c.apps.example.com"
    assert hostnames.source("platform_domain") == "saved"
    assert hostnames.source("engine_public_ip") == "env"

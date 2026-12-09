import pytest

from app.services import registry_auth as ra


@pytest.mark.parametrize("ref,registry", [
    ("nginx", "docker.io"),
    ("nginx:1.27", "docker.io"),
    ("library/nginx", "docker.io"),
    ("myorg/app:2", "docker.io"),
    ("docker.io/myorg/app", "docker.io"),
    ("index.docker.io/myorg/app", "docker.io"),
    ("ghcr.io/org/app:1.0", "ghcr.io"),
    ("GHCR.io/org/app", "ghcr.io"),
    ("localhost/app", "localhost"),
    ("localhost:5000/app:latest", "localhost:5000"),
    ("registry.example.com:8443/team/app@sha256:" + "a" * 64, "registry.example.com:8443"),
    ("123456789012.dkr.ecr.us-east-1.amazonaws.com/app:1", "123456789012.dkr.ecr.us-east-1.amazonaws.com"),
])
def test_registry_of(ref, registry):
    assert ra.registry_of(ref) == registry


@pytest.mark.parametrize("value,expected", [
    ("https://ghcr.io/", "ghcr.io"),
    ("https://index.docker.io/v1/", "docker.io"),
    ("registry-1.docker.io", "docker.io"),
    ("Registry.Example.com:5000", "registry.example.com:5000"),
])
def test_normalize_registry(value, expected):
    assert ra.normalize_registry(value) == expected


@pytest.mark.parametrize("bad", ["", "bad host", "ghcr.io/x", "-x"])
def test_normalize_registry_rejects(bad):
    if bad == "ghcr.io/x":  # path is stripped, host kept
        assert ra.normalize_registry(bad) == "ghcr.io"
        return
    with pytest.raises(ValueError):
        ra.normalize_registry(bad)


@pytest.mark.parametrize("bad", ["", "-it alpine", "alpine; rm -rf /", "a b", "x" * 600])
def test_validate_image_ref_rejects(bad):
    with pytest.raises(ValueError):
        ra.validate_image_ref(bad)


def test_validate_image_ref_accepts_digest():
    ref = "ghcr.io/org/app@sha256:" + "b" * 64
    assert ra.validate_image_ref(ref) == ref


def test_explain_auth_errors_suggest_login():
    msg = ra._explain("ghcr.io/org/private:1", "unauthorized: authentication required", had_auth=False)
    assert "registry login ghcr.io" in msg
    msg = ra._explain("ghcr.io/org/private:1", "denied", had_auth=True)
    assert "stored ghcr.io credentials" in msg
    assert "login" not in ra._explain("nginx:nope", "manifest unknown", had_auth=False)


class _Img:
    def __init__(self, digests):
        self.attrs = {"RepoDigests": digests}


class _Images:
    def __init__(self, digests):
        self._d = digests

    def get(self, ref):
        return _Img(self._d)


class _Client:
    def __init__(self, digests):
        self.images = _Images(digests)


def test_pinned_ref_matches_repository():
    d = "sha256:" + "c" * 64
    client = _Client([f"other/repo@{d}", f"ghcr.io/org/app@{d}"])
    assert ra.pinned_ref(client, "ghcr.io/org/app:latest") == f"ghcr.io/org/app@{d}"
    assert ra.pinned_ref(_Client([f"alpine@{d}"]), "alpine:3.20") == f"alpine@{d}"
    # Locally built image without a registry digest stays as-is.
    assert ra.pinned_ref(_Client([]), "ae-site:abc") == "ae-site:abc"

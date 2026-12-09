"""Storage connections and site mounts: validation, plugin options and deploy plans."""

import io
import json
import tarfile
import uuid
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.services import storage
from app.services.storage import StorageError


@pytest.fixture(autouse=True)
def host_roots(monkeypatch):
    monkeypatch.setattr(settings, "storage_host_roots", "/srv/adhara, /mnt/shared")


def conn(kind="s3", name="media", config=None, secret=None):
    return SimpleNamespace(id=uuid.uuid4(), name=name, kind=kind, config=config or {},
                           secret_encrypted=storage.seal(secret))


def mount(c, *, mode="mount", mount_path="/data", sub_path="", read_only=False, env_prefix=None,
          standard_env=False):
    return SimpleNamespace(id=uuid.uuid4(), storage=c, mode=mode, mount_path=mount_path, sub_path=sub_path,
                           read_only=read_only, env_prefix=env_prefix, standard_env=standard_env)


SA = {"type": "service_account", "client_email": "app@proj.iam.gserviceaccount.com",
      "private_key": "-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n", "project_id": "proj"}


# ── Connections ──────────────────────────────────────────────


class TestValidateConnection:
    def test_names_are_slugs(self):
        for bad in ("Media", "my_files", "-x", "", "a" * 64):
            with pytest.raises(StorageError, match="name"):
                storage.validate_connection("volume", bad, {}, None)
        assert storage.validate_connection("volume", "user-files", {}, None) == ({}, None)

    def test_unknown_kind(self):
        with pytest.raises(StorageError, match="kind"):
            storage.validate_connection("nfs", "x1", {}, None)

    def test_s3_defaults_to_aws(self):
        cfg, secret = storage.validate_connection("s3", "media", {"bucket": "my-bucket"}, None)
        assert cfg == {"bucket": "my-bucket", "prefix": "", "endpoint": "", "region": "us-east-1",
                       "provider": "AWS", "cache_mode": "writes"}
        assert secret is None  # host IAM role

    def test_s3_compatible_endpoint(self):
        cfg, secret = storage.validate_connection(
            "s3", "media", {"bucket": "media", "endpoint": "minio:9000/", "prefix": "/a/b/"},
            {"access_key_id": "AK", "secret_access_key": "SK"})
        assert cfg["endpoint"] == "https://minio:9000"
        assert cfg["provider"] == "Other" and cfg["region"] == "" and cfg["prefix"] == "a/b"
        assert secret == {"access_key_id": "AK", "secret_access_key": "SK"}

    @pytest.mark.parametrize("config,match", [
        ({"bucket": "Bad_Bucket"}, "bucket"),
        ({"bucket": "ok-bucket", "endpoint": "ftp://x"}, "endpoint"),
        ({"bucket": "ok-bucket", "endpoint": "https://x/path"}, "endpoint"),
        ({"bucket": "ok-bucket", "provider": "Dropbox"}, "provider"),
        ({"bucket": "ok-bucket", "prefix": "../up"}, "prefix"),
        ({"bucket": "ok-bucket", "cache_mode": "huge"}, "cache_mode"),
    ])
    def test_s3_rejects(self, config, match):
        with pytest.raises(StorageError, match=match):
            storage.validate_connection("s3", "media", config, None)

    def test_s3_needs_both_keys(self):
        with pytest.raises(StorageError, match="both"):
            storage.validate_connection("s3", "media", {"bucket": "media"}, {"access_key_id": "AK"})
        with pytest.raises(StorageError, match="unknown"):
            storage.validate_connection("s3", "media", {"bucket": "media"}, {"token": "x"})

    def test_update_without_credentials_keeps_them(self):
        old = {"access_key_id": "AK", "secret_access_key": "SK"}
        _, secret = storage.validate_connection("s3", "media", {"bucket": "media"}, None, existing_secret=old)
        assert secret == old

    def test_gcs_service_account(self):
        cfg, secret = storage.validate_connection(
            "gcs", "assets", {"bucket": "my.assets", "project_number": " 123 "},
            {"service_account_json": json.dumps(SA)})
        assert cfg == {"bucket": "my.assets", "prefix": "", "project_number": "123", "cache_mode": "writes"}
        assert json.loads(secret["service_account_json"])["client_email"] == SA["client_email"]

    def test_gcs_rejects_other_json(self):
        with pytest.raises(StorageError, match="service-account"):
            storage.validate_connection("gcs", "assets", {"bucket": "assets"},
                                        {"service_account_json": '{"type": "authorized_user"}'})
        with pytest.raises(StorageError, match="JSON"):
            storage.validate_connection("gcs", "assets", {"bucket": "assets"}, {"service_account_json": "nope"})

    def test_volumes_and_host_paths_take_no_credentials(self):
        with pytest.raises(StorageError, match="no credentials"):
            storage.validate_connection("volume", "data", {}, {"password": "x"})

    def test_host_path_must_be_inside_roots(self):
        cfg, _ = storage.validate_connection("host_path", "shared", {"path": "/srv/adhara/team/../shared"}, None)
        assert cfg == {"path": "/srv/adhara/shared"}
        assert storage.validate_host_path("/mnt/shared") == "/mnt/shared"
        for bad in ("/etc", "/srv/adhara-other", "/srv/adhara/../../etc", "relative/path", "/srv/adhara:/x"):
            with pytest.raises(StorageError):
                storage.validate_host_path(bad)

    def test_host_paths_disabled_without_roots(self, monkeypatch):
        monkeypatch.setattr(settings, "storage_host_roots", "")
        with pytest.raises(StorageError, match="disabled"):
            storage.validate_host_path("/srv/adhara")


# ── Mounts ───────────────────────────────────────────────────


class TestValidateMount:
    def test_mount_path_rules(self):
        c = conn("volume", "user-files")
        v = storage.validate_mount(c, mode="mount", mount_path="/app/data/", sub_path="a//b", env_prefix=None)
        assert v == {"mode": "mount", "mount_path": "/app/data", "sub_path": "a/b",
                     "env_prefix": "STORAGE_USER_FILES"}
        for bad in ("relative", "/", "/etc", "/proc/x", "/usr/lib", "/data:/x", None):
            with pytest.raises(StorageError, match="mount_path"):
                storage.validate_mount(c, mode="mount", mount_path=bad, sub_path="", env_prefix=None)
        with pytest.raises(StorageError, match="sub_path"):
            storage.validate_mount(c, mode="mount", mount_path="/data", sub_path="../x", env_prefix=None)

    def test_env_mode_is_for_buckets(self):
        with pytest.raises(StorageError, match="env"):
            storage.validate_mount(conn("volume", "data"), mode="env", mount_path=None, sub_path="",
                                   env_prefix=None)
        v = storage.validate_mount(conn("s3"), mode="env", mount_path=None, sub_path="", env_prefix="MEDIA")
        assert v["mount_path"] == "env:MEDIA"  # keeps one env mount per prefix per site

    def test_env_prefix_format(self):
        with pytest.raises(StorageError, match="env_prefix"):
            storage.validate_mount(conn("s3"), mode="env", mount_path=None, sub_path="", env_prefix="media")


# ── Bucket volumes ───────────────────────────────────────────


class TestRcloneOptions:
    def test_s3_with_keys(self):
        c = conn("s3", config={"bucket": "media", "prefix": "site", "provider": "Minio", "region": "us-east-1",
                               "endpoint": "http://minio:9000", "cache_mode": "full"},
                 secret={"access_key_id": "AK", "secret_access_key": "SK"})
        opts = storage.rclone_options(c, mount(c, sub_path="uploads", read_only=True))
        assert opts == {
            "type": "s3", "path": "media/site/uploads", "allow-other": "true", "vfs-cache-mode": "full",
            "read-only": "true", "s3-provider": "Minio", "s3-region": "us-east-1",
            "s3-endpoint": "http://minio:9000", "s3-access-key-id": "AK", "s3-secret-access-key": "SK",
        }

    def test_s3_host_role(self):
        c = conn("s3", config={"bucket": "media", "provider": "AWS"})
        opts = storage.rclone_options(c, mount(c))
        assert opts["s3-env-auth"] == "true" and "s3-access-key-id" not in opts

    def test_gcs(self):
        c = conn("gcs", config={"bucket": "assets", "project_number": "42"},
                 secret={"service_account_json": json.dumps(SA)})
        opts = storage.rclone_options(c, mount(c))
        assert opts["type"] == "gcs" and opts["path"] == "assets"
        assert opts["gcs-project-number"] == "42" and opts["gcs-bucket-policy-only"] == "true"
        assert json.loads(opts["gcs-service-account-credentials"]) == SA

    def test_volume_name_changes_with_options(self):
        c = conn("s3", config={"bucket": "media"})
        m = mount(c)
        a = storage.mount_volume_name(m, storage.rclone_options(c, m))
        c.config = {"bucket": "media", "cache_mode": "full"}
        b = storage.mount_volume_name(m, storage.rclone_options(c, m))
        assert a != b and a.startswith("ae-mnt-") and a[:20] == b[:20]


# ── Deploy plans ─────────────────────────────────────────────


def plan(monkeypatch, mounts, plugin=None):
    monkeypatch.setattr(storage, "site_mounts", lambda db, site_id: mounts)
    return storage.plan_for_site(None, SimpleNamespace(id=uuid.uuid4()), plugin=plugin)


class TestPlan:
    def test_no_mounts(self, monkeypatch):
        assert plan(monkeypatch, []).empty

    def test_volume_with_sub_path(self, monkeypatch):
        c = conn("volume", "user-files")
        p = plan(monkeypatch, [mount(c, mount_path="/data", sub_path="site-a", read_only=True)])
        (m,) = p.mounts
        assert m["Target"] == "/data" and m["Source"] == f"ae-storage-{c.id}" and m["ReadOnly"]
        assert m["VolumeOptions"]["Subpath"] == "site-a"
        assert p.subdirs == [("volume", f"ae-storage-{c.id}", "site-a")]
        assert p.env == {"STORAGE_USER_FILES_PATH": "/data"}

    def test_host_path(self, monkeypatch):
        c = conn("host_path", "shared", config={"path": "/srv/adhara/shared"})
        p = plan(monkeypatch, [mount(c, mount_path="/shared", sub_path="team")])
        assert p.mounts[0]["Type"] == "bind" and p.mounts[0]["Source"] == "/srv/adhara/shared/team"

    def test_host_path_outside_roots_now_fails(self, monkeypatch):
        c = conn("host_path", "shared", config={"path": "/srv/adhara/shared"})
        monkeypatch.setattr(settings, "storage_host_roots", "/elsewhere")
        with pytest.raises(StorageError, match="outside"):
            plan(monkeypatch, [mount(c)])

    def test_s3_env(self, monkeypatch):
        c = conn("s3", config={"bucket": "media", "prefix": "p", "provider": "AWS", "region": "eu-west-1"},
                 secret={"access_key_id": "AK", "secret_access_key": "SK"})
        p = plan(monkeypatch, [mount(c, mode="env", mount_path="env:STORAGE_MEDIA", sub_path="u",
                                     standard_env=True)])
        assert p.mounts == [] and p.files == {}
        assert p.env == {
            "STORAGE_MEDIA_BUCKET": "media", "STORAGE_MEDIA_PREFIX": "p/u", "STORAGE_MEDIA_PROVIDER": "AWS",
            "STORAGE_MEDIA_REGION": "eu-west-1", "STORAGE_MEDIA_ACCESS_KEY_ID": "AK",
            "STORAGE_MEDIA_SECRET_ACCESS_KEY": "SK", "AWS_ACCESS_KEY_ID": "AK", "AWS_SECRET_ACCESS_KEY": "SK",
            "AWS_REGION": "eu-west-1", "AWS_DEFAULT_REGION": "eu-west-1",
        }

    def test_gcs_env_writes_key_file(self, monkeypatch):
        c = conn("gcs", "assets", config={"bucket": "assets"}, secret={"service_account_json": json.dumps(SA)})
        p = plan(monkeypatch, [mount(c, mode="env", env_prefix="ASSETS", standard_env=True)])
        (path,) = p.files
        assert path.startswith(storage.CREDENTIALS_DIR + "/assets-")
        assert json.loads(p.files[path]) == SA
        assert p.env["ASSETS_CREDENTIALS_FILE"] == path == p.env["GOOGLE_APPLICATION_CREDENTIALS"]

    def test_bucket_mount_needs_plugin(self, monkeypatch):
        c = conn("s3", config={"bucket": "media"})
        with pytest.raises(StorageError, match="plugin"):
            plan(monkeypatch, [mount(c)], plugin={"installed": False})
        p = plan(monkeypatch, [mount(c)], plugin={"installed": True, "enabled": True, "driver": "rclone:latest"})
        (vol,) = p.volume_names
        assert p.volumes[0][0] == vol and p.volumes[0][1] == "rclone:latest"
        assert p.mounts[0]["Source"] == vol


def test_tar_files_has_only_files():
    data = storage.tar_files({"/run/adhara/storage/a.json": b"{}"})
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        (info,) = tar.getmembers()  # no folder entries: /run keeps its own mode
        assert info.name == "run/adhara/storage/a.json" and info.mode == 0o444 and info.mtime > 0


def test_secrets_round_trip():
    c = conn("s3", secret={"access_key_id": "AKIAEXAMPLE1234", "secret_access_key": "SK"})
    assert "AKIA" not in c.secret_encrypted
    assert storage.unseal(c)["access_key_id"] == "AKIAEXAMPLE1234"
    assert storage.credential_hint(c).startswith("access key AKIA")
    assert storage.unseal(conn("volume")) == {}

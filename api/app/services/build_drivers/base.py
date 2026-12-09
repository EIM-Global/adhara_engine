"""
Abstract base class for build drivers.

Build drivers are responsible for taking source code and producing a
Docker image. They are decoupled from deployment — a build driver doesn't
know where the image will be deployed.

The pipeline orchestrator calls:
  1. driver.clone(request)   — get source code
  2. driver.scan(request)    — static analysis (optional)
  3. driver.build(request)   — produce Docker image
  4. driver.push(request)    — push to registry (optional)
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class BuildRequest:
    """Input to a build driver."""

    site_id: str
    site_slug: str
    tenant_slug: str
    workspace_slug: str

    # Source
    source_type: str  # "git_repo", "docker_image", "docker_registry", "upload"
    source_url: str | None = None
    git_ref: str | None = None  # "refs/heads/main"
    commit_sha: str | None = None

    # Git credentials (for private repos)
    git_token_username: str | None = None
    git_token: str | None = None

    # Build config
    dockerfile_path: str = "Dockerfile"
    build_command: str | None = None
    build_env: dict[str, str] = field(default_factory=dict)

    # Scan config
    scan_enabled: bool = False
    scan_fail_on: str = "critical"  # "critical", "high", "medium", "low"

    # Working copy of the source, set by the clone stage (git) or by the
    # pipeline before clone (upload). The pipeline passes it to scan/build
    # and deletes it when the run finishes.
    source_dir: str | None = None

    # Registry (for push stage)
    registry_url: str | None = None  # e.g., "localhost:5000"

    # Logging callback — called with (stage_name, log_line) for real-time logs
    log_callback: Callable[[str, str], None] | None = None


@dataclass
class BuildResult:
    """Output from a build driver."""

    success: bool
    image_tag: str | None = None  # "ae-mysite:latest" or "registry/ae-mysite:sha-abc123"
    image_digest: str | None = None  # "sha256:..."
    error: str | None = None

    # Per-stage logs
    clone_logs: str = ""
    scan_logs: str = ""
    build_logs: str = ""
    push_logs: str = ""

    # Scan results
    scan_passed: bool | None = None  # None = not scanned
    scan_findings: dict | None = None  # structured scan output

    # Timing
    clone_duration_ms: int | None = None
    scan_duration_ms: int | None = None
    build_duration_ms: int | None = None
    push_duration_ms: int | None = None


class BuildDriver(ABC):
    """Abstract interface for build drivers.

    Each driver implements the four build stages. The pipeline orchestrator
    calls them in sequence: clone -> scan -> build -> push.

    Drivers that don't support a stage (e.g., scan) should return a
    successful result with the stage skipped.
    """

    @abstractmethod
    async def clone(self, request: BuildRequest) -> BuildResult:
        """Clone or fetch source code. Returns result with clone_logs populated.

        For git_repo: clone the repository to a temp directory.
        For docker_image: no-op (image already exists).
        For docker_registry: no-op (will pull in build stage).
        For upload: no-op — the pipeline extracts the stored archive into
        request.source_dir before calling clone.

        Drivers that create a working directory must set request.source_dir.
        """
        ...

    @abstractmethod
    async def scan(self, request: BuildRequest, clone_dir: str | None) -> BuildResult:
        """Run static analysis on source code.

        Returns result with scan_logs and scan_findings populated.
        If scan_enabled is False, returns success with scan_passed=None.
        """
        ...

    @abstractmethod
    async def build(self, request: BuildRequest, clone_dir: str | None) -> BuildResult:
        """Build a Docker image from source.

        Returns result with image_tag and build_logs populated.
        """
        ...

    @abstractmethod
    async def push(self, request: BuildRequest, image_tag: str) -> BuildResult:
        """Push built image to a registry.

        Returns result with image_tag (registry-qualified) populated.
        If no registry is configured, returns the local image tag.
        """
        ...


# ── Shared helpers ──────────────────────────────────────────────────

_LOCAL_REGISTRY_HOSTS = ("localhost", "127.0.0.1", "registry")
_UNREACHABLE_MARKERS = (
    "connection refused", "no such host", "server misbehaving",
    "i/o timeout", "connect: cannot assign", "network is unreachable",
)


def local_registry_unreachable(registry_url: str | None, error_text: str) -> bool:
    """True if a push failed only because the engine's own registry is not running.

    The registry is an optional compose profile. On a single-host engine the
    image built by the local daemon is enough to deploy, so drivers treat an
    unreachable *local* registry as "skip push", never a failed pipeline.
    Remote registries still fail loudly.
    """
    if not registry_url:
        return False
    host = registry_url.split("/", 1)[0].split(":", 1)[0]
    text = (error_text or "").lower()
    return host in _LOCAL_REGISTRY_HOSTS and any(m in text for m in _UNREACHABLE_MARKERS)


def registry_skipped_result(image_tag: str, logs: list[str], started: float, reason: str) -> BuildResult:
    """Successful push result that keeps the local image (see local_registry_unreachable)."""
    import time

    logs.append(
        f"Registry {reason} — skipping push and deploying the local image {image_tag}. "
        "Enable the 'registry' compose profile to keep images in the registry."
    )
    return BuildResult(
        success=True,
        image_tag=image_tag,
        push_logs="\n".join(logs),
        push_duration_ms=int((time.monotonic() - started) * 1000),
    )

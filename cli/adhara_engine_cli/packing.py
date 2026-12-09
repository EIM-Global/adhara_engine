"""Turn a local directory into an upload for the engine.

Skips things that should never be shipped: VCS metadata, dependency folders,
caches, and secrets (.env files, private keys). A `.adharaignore` file in the
directory adds patterns (fnmatch-style, one per line, `#` comments; a pattern
ending in `/` matches a directory).
"""

from __future__ import annotations

import fnmatch
import io
import os
import tarfile
from pathlib import Path

DEFAULT_IGNORES = [
    ".git/", ".hg/", ".svn/", "node_modules/", "__pycache__/", ".venv/", "venv/",
    ".mypy_cache/", ".pytest_cache/", ".ruff_cache/", ".next/cache/", ".DS_Store",
    "*.pyc", "*.pyo",
    # Secrets: never upload by default. Set them with `env set` instead.
    ".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*",
]
MAX_FILE_BYTES = 50 * 1024 * 1024


def _load_patterns(root: Path) -> list[str]:
    patterns = list(DEFAULT_IGNORES)
    extra = root / ".adharaignore"
    if extra.is_file():
        for line in extra.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                patterns.append(line)
    return patterns


def _ignored(rel: str, is_dir: bool, patterns: list[str]) -> bool:
    name = rel.rsplit("/", 1)[-1]
    for pat in patterns:
        if pat.endswith("/"):
            if is_dir and (fnmatch.fnmatch(name, pat[:-1]) or fnmatch.fnmatch(rel, pat[:-1])):
                return True
        elif fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel, pat):
            return True
    return False


def collect(root: str | os.PathLike) -> list[tuple[str, Path]]:
    """Return [(relative_path, absolute_path)] of files to ship, sorted."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"{root} is not a directory")
    patterns = _load_patterns(root)
    out: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(dirpath, root)
        rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
        dirnames[:] = sorted(
            d for d in dirnames
            if not _ignored(f"{rel_dir}/{d}".lstrip("/"), True, patterns)
            and not os.path.islink(os.path.join(dirpath, d))
        )
        for fn in sorted(filenames):
            rel = f"{rel_dir}/{fn}".lstrip("/")
            full = Path(dirpath) / fn
            if full.is_symlink() or not full.is_file() or _ignored(rel, False, patterns):
                continue
            if full.stat().st_size > MAX_FILE_BYTES:
                raise ValueError(f"{rel} is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
            out.append((rel, full))
    if not out:
        raise ValueError(f"No files to upload in {root}")
    return out


def tar_directory(root: str | os.PathLike) -> tuple[bytes, int]:
    """Pack a directory into tar.gz bytes. Returns (archive, file_count)."""
    files = collect(root)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, full in files:
            info = tf.gettarinfo(str(full), arcname=rel)
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with open(full, "rb") as fh:
                tf.addfile(info, fh)
    return buf.getvalue(), len(files)

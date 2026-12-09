"""Test settings: the app builds its DB engine at import, so give it a URL.

Unit tests never connect. Integration tests (marked `integration`) use
TEST_DATABASE_URL and are skipped when it is unset.
"""

import os

os.environ.setdefault(
    "DATABASE_URL",
    os.environ.get("TEST_DATABASE_URL", "postgresql://engine:engine@localhost:5432/adhara_engine_test"),
)
os.environ.setdefault("ENGINE_SECRET_KEY", "test-secret")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379")

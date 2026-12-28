import os
import secrets
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TEST_DATABASE_DIRECTORY = None
os.environ["APP_ENV"] = "test"

if os.getenv("RESEARCH_OS_TEST_POSTGRES", "").strip() == "1":
    database_url = os.getenv("DATABASE_URL", "")
    parsed = urlparse(database_url)
    if not database_url.startswith("postgresql://") or parsed.hostname not in {
        "localhost", "127.0.0.1", "postgres"
    }:
        raise RuntimeError(
            "PostgreSQL integration tests require an explicitly enabled local test database"
        )
else:
    _TEST_DATABASE_DIRECTORY = tempfile.TemporaryDirectory(prefix="research-os-tests-")
    os.environ["DATABASE_URL"] = (
        f"sqlite:///{Path(_TEST_DATABASE_DIRECTORY.name) / 'research_os_test.db'}"
    )

os.environ["JWT_SECRET"] = secrets.token_urlsafe(48)
os.environ["JWT_ALGORITHM"] = "HS256"


def pytest_unconfigure(config):
    if _TEST_DATABASE_DIRECTORY is not None:
        _TEST_DATABASE_DIRECTORY.cleanup()

import shutil
import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def short_dir():
    """A temp dir with a short path: macOS caps unix socket paths at 104 bytes."""
    d = Path(tempfile.mkdtemp(prefix="bb-", dir="/tmp"))
    yield d
    shutil.rmtree(d, ignore_errors=True)

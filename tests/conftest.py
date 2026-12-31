"""Shared homes for tests that open Unix sockets."""

from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


@pytest.fixture
def short() -> Iterator[Path]:
    with TemporaryDirectory(dir="/tmp") as home:
        yield Path(home)

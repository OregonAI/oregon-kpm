"""Shared pytest fixtures."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import enumerate_kpm as ek  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_sweep_cache(tmp_path, monkeypatch):
    """build() writes SWEEP_CACHE; never let a test overwrite the real sweep (oregon-kpm#91)."""
    monkeypatch.setattr(ek, "SWEEP_CACHE", tmp_path / "swept-urls.txt")

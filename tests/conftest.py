"""Shared test isolation: never touch the real ~/.szswap or ~/.claude."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_swapsz_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SWAPSZ_HOME", str(tmp_path / "swapsz-home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.delenv("SWAPSZ_CLAUDE_DIR", raising=False)

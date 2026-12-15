"""Tests for the npm/bun bootstrap shim (skipped when node is unavailable)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

BOOTSTRAP = Path(__file__).resolve().parents[1] / "npm" / "lib" / "bootstrap.js"


def _make_layout(root: Path, init_source: str = "VALUE = 1\n") -> Path:
    (root / "npm" / "lib").mkdir(parents=True)
    shutil.copy2(BOOTSTRAP, root / "npm" / "lib" / "bootstrap.js")
    (root / "package.json").write_text(
        json.dumps({"name": "szswap", "version": "0.1.0"}), encoding="utf-8"
    )
    (root / "pyproject.toml").write_text("[project]\nname='szswap'\n", encoding="utf-8")
    src = root / "src" / "szswap"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text(init_source, encoding="utf-8")
    return root


def _fingerprint(root: Path) -> str:
    script = f'process.stdout.write(require({json.dumps(str(root / "npm" / "lib" / "bootstrap.js"))}).sourceFingerprint())'
    result = subprocess.run(
        [NODE, "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return result.stdout.strip()


def test_source_fingerprint_is_stable_and_sensitive(tmp_path: Path) -> None:
    root = _make_layout(tmp_path / "pkg")
    first = _fingerprint(root)
    assert len(first) == 64
    assert _fingerprint(root) == first

    # Changing a packaged source file must invalidate an existing venv marker,
    # otherwise `npm install` of a new build of the same version stays stale.
    (root / "src" / "szswap" / "__init__.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert _fingerprint(root) != first


def test_venv_paths_follow_env_overrides(tmp_path: Path) -> None:
    root = _make_layout(tmp_path / "pkg")
    venv = tmp_path / "custom-venv"
    script = (
        f"const b = require({json.dumps(str(root / 'npm' / 'lib' / 'bootstrap.js'))});"
        "process.stdout.write(b.venvPython());"
    )
    result = subprocess.run(
        [NODE, "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env={
            "PATH": "/usr/bin:/bin",
            "SZSWAP_VENV": str(venv),
            "HOME": str(tmp_path),
        },
    )
    assert Path(result.stdout.strip()) == venv / "bin" / "python" or result.stdout.strip().endswith(
        "python.exe"
    )


def test_explicit_missing_python_does_not_launch_another(tmp_path):
    import os
    script = f'require({json.dumps(str(BOOTSTRAP))}).findPython()'
    result = subprocess.run(
        [NODE, "-e", script], capture_output=True, text=True, timeout=10,
        env={**os.environ, "SZSWAP_PYTHON": str(tmp_path / "missing")},
    )
    assert result.returncode != 0
    assert "SZSWAP_PYTHON" in result.stderr


@pytest.mark.parametrize("fail", [False, True])
def test_bootstrap_replaces_mixed_interpreter_and_rolls_back(tmp_path, fail):
    import os
    import sys

    venv = tmp_path / "venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text("version = 3.14")
    (venv / ".szswap-installed").write_text('{"version":"old"}')
    (venv / "old-python").touch()
    script = """
const child = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const original = child.spawnSync;
const dir = process.env.SZSWAP_VENV;
let installed = false;
child.spawnSync = (cmd, args, opts) => {
  if (args.includes("venv") && fs.existsSync(path.join(dir, "old-python"))) {
    throw Error("Attempted in-place upgrade");
  }
  if (args.includes("install")) {
    const check = original(cmd, ["-I", "-m", "pip", "--version"], opts);
    if (check.status !== 0) throw Error("Missing pip");
    installed = true;
    return {status: process.env.FAIL_INSTALL === "yes" ? 1 : 0};
  }
  if (args.includes("import pip, szswap.cli")) return {status: installed ? 0 : 1};
  return original(cmd, args, opts);
};
require(process.env.BOOTSTRAP).ensureVenv();
"""
    result = subprocess.run(
        [NODE, "-e", script], capture_output=True, text=True, timeout=90,
        env={**os.environ, "BOOTSTRAP": str(BOOTSTRAP), "SZSWAP_VENV": str(venv),
             "SZSWAP_PYTHON": sys.executable, "FAIL_INSTALL": "yes" if fail else "no"},
    )
    if fail:
        assert result.returncode != 0 and "failed with exit code 1" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
    assert (venv / "old-python").exists() == fail
    assert not list(tmp_path.glob("venv.backup-*"))


def test_nested_module_changes_invalidate_install(tmp_path: Path) -> None:
    root = _make_layout(tmp_path / "pkg")
    module = root / "src/szswap/codex/auth.py"
    module.parent.mkdir()
    module.write_text("VALUE = 1")
    original = _fingerprint(root)
    module.write_text("VALUE = 2")
    assert _fingerprint(root) != original

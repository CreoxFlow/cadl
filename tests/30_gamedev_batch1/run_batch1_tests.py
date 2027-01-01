#!/usr/bin/env python3
"""CADL Game-Dev Batch 1 Verification Suite (cadl-input, cadl-camera, cadl-scene, cadl-save)."""

import json
import os
import platform
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IS_WIN = platform.system() == "Windows"
CADLC = ROOT / ("cadlc_native.exe" if IS_WIN else "cadlc_native")
TEST_CADL = Path(__file__).resolve().parent / "test_batch1.cadl"


def main():
    assert CADLC.exists(), f"Missing native compiler: {CADLC}"
    print("[Batch 1] Testing Game-Dev Packages (cadl-input, cadl-camera, cadl-scene, cadl-save)...")

    idx_data = json.loads((ROOT / "packages" / "index.json").read_text(encoding="utf-8"))
    for pkg in ("cadl-input", "cadl-camera", "cadl-scene", "cadl-save"):
        toml_p = ROOT / "packages" / pkg / "cadl.toml"
        lib_p = ROOT / "packages" / pkg / "src" / "lib.cadl"
        assert toml_p.exists() and lib_p.exists(), f"Incomplete package {pkg}"
        assert pkg in idx_data["packages"], f"Missing {pkg} in packages/index.json"

    with tempfile.TemporaryDirectory(prefix="cadl_batch1_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        out_exe = td_path / ("test_batch1.exe" if IS_WIN else "test_batch1")

        build = subprocess.run(
            [str(CADLC), "build", str(TEST_CADL), "-o", str(out_exe), "--no-cache"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if build.returncode != 0:
            raise AssertionError(
                f"Batch 1 build failed ({build.returncode}):\nSTDOUT:\n{build.stdout}\nSTDERR:\n{build.stderr}"
            )

        env = os.environ.copy()
        env["CADL_BATCH1_TMP"] = str(td_path)
        run = subprocess.run(
            [str(out_exe)],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        print(run.stdout.strip())
        if run.returncode != 0:
            raise AssertionError(
                f"Batch 1 runtime test failed (exit {run.returncode}):\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}"
            )
        assert "ALL 4 PACKAGES VERIFIED!" in run.stdout

    print("PASS: CADL Game-Dev Batch 1 (cadl-input, cadl-camera, cadl-scene, cadl-save)")


if __name__ == "__main__":
    main()

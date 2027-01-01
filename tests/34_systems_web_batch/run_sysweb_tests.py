#!/usr/bin/env python3
"""CADL Systems & Web Batch Verification Suite (cadl-crypto, cadl-http, cadl-ws, cadl-sqlite, cadl-cli)."""

import json
import platform
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IS_WIN = platform.system() == "Windows"
CADLC = ROOT / ("cadlc_native.exe" if IS_WIN else "cadlc_native")
TEST_CADL = Path(__file__).resolve().parent / "test_sysweb.cadl"
PKGS = ("cadl-crypto", "cadl-http", "cadl-ws", "cadl-sqlite", "cadl-cli")


def main():
    assert CADLC.exists(), f"Missing native compiler: {CADLC}"
    print("[Systems & Web Batch] Testing cadl-crypto, cadl-http, cadl-ws, cadl-sqlite, cadl-cli...")

    idx_data = json.loads((ROOT / "packages" / "index.json").read_text(encoding="utf-8"))
    for pkg in PKGS:
        toml_p = ROOT / "packages" / pkg / "cadl.toml"
        lib_p = ROOT / "packages" / pkg / "src" / "lib.cadl"
        assert toml_p.exists() and lib_p.exists(), f"Incomplete package {pkg}"
        assert pkg in idx_data["packages"], f"Missing {pkg} in packages/index.json"
    assert len(idx_data["packages"]) >= 26, f"Expected >=26 packages in index.json, got {len(idx_data['packages'])}"

    with tempfile.TemporaryDirectory(prefix="cadl_sysweb_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        out_exe = td_path / ("test_sysweb.exe" if IS_WIN else "test_sysweb")

        build = subprocess.run(
            [str(CADLC), "build", str(TEST_CADL), "-o", str(out_exe), "--no-cache"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if build.returncode != 0:
            raise AssertionError(
                f"Systems & Web build failed ({build.returncode}):\nSTDOUT:\n{build.stdout}\nSTDERR:\n{build.stderr}"
            )

        run = subprocess.run(
            [str(out_exe)],
            cwd=str(td_path),
            capture_output=True,
            text=True,
        )
        print(run.stdout.strip())
        if run.returncode != 0:
            raise AssertionError(
                f"Systems & Web runtime test failed (exit {run.returncode}):\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}"
            )
        assert "ALL 5 SYSTEMS & WEB PACKAGES VERIFIED!" in run.stdout

    print("PASS: CADL Systems & Web Batch (cadl-crypto, cadl-http, cadl-ws, cadl-sqlite, cadl-cli)")


if __name__ == "__main__":
    main()

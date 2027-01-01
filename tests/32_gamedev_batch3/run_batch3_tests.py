#!/usr/bin/env python3
"""CADL Game-Dev Batch 3 Verification Suite (cadl-tilemap, cadl-noise, cadl-ai, cadl-spatial)."""

import json
import os
import platform
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IS_WIN = platform.system() == "Windows"
CADLC = ROOT / ("cadlc_native.exe" if IS_WIN else "cadlc_native")
TEST_CADL = Path(__file__).resolve().parent / "test_batch3.cadl"


def write_fixtures(d: Path):
    # 1. Valid Tiled JSON (.tmj): 4x3 grid, bottom row solid (greedy-merged into 1 box) + 2 spawns
    tiled = {
        "width": 4,
        "height": 3,
        "tilewidth": 16,
        "tileheight": 16,
        "layers": [
            {
                "type": "tilelayer",
                "name": "Ground",
                "data": [
                    0, 0, 0, 0,
                    0, 0, 0, 0,
                    1, 1, 1, 1
                ]
            },
            {
                "type": "objectgroup",
                "name": "Spawns",
                "objects": [
                    {"name": "PlayerSpawn", "x": 16, "y": 16},
                    {"name": "GoblinSpawn", "x": 48, "y": 16}
                ]
            }
        ]
    }
    (d / "dungeon.tmj").write_text(json.dumps(tiled, indent=2), encoding="utf-8")

    # 2. Valid LDtk JSON (.ldtk): 4x2 IntGrid + 1 EntityInstance
    ldtk = {
        "levels": [
            {
                "layerInstances": [
                    {
                        "__cWid": 4,
                        "__cHei": 2,
                        "__gridSize": 16,
                        "intGridCsv": [0, 0, 0, 0, 1, 1, 1, 1],
                        "entityInstances": [
                            {"__identifier": "HeroStart", "px": [32, 16]}
                        ]
                    }
                ]
            }
        ]
    }
    (d / "overworld.ldtk").write_text(json.dumps(ldtk, indent=2), encoding="utf-8")


def main():
    assert CADLC.exists(), f"Missing native compiler: {CADLC}"
    print("[Batch 3] Testing Game-Dev Packages (cadl-tilemap, cadl-noise, cadl-ai, cadl-spatial)...")

    idx_data = json.loads((ROOT / "packages" / "index.json").read_text(encoding="utf-8"))
    for pkg in ("cadl-tilemap", "cadl-noise", "cadl-ai", "cadl-spatial"):
        toml_p = ROOT / "packages" / pkg / "cadl.toml"
        lib_p = ROOT / "packages" / pkg / "src" / "lib.cadl"
        assert toml_p.exists() and lib_p.exists(), f"Incomplete package {pkg}"
        assert pkg in idx_data["packages"], f"Missing {pkg} in packages/index.json"

    with tempfile.TemporaryDirectory(prefix="cadl_batch3_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        write_fixtures(td_path)
        out_exe = td_path / ("test_batch3.exe" if IS_WIN else "test_batch3")

        build = subprocess.run(
            [str(CADLC), "build", str(TEST_CADL), "-o", str(out_exe), "--no-cache"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if build.returncode != 0:
            raise AssertionError(
                f"Batch 3 build failed ({build.returncode}):\nSTDOUT:\n{build.stdout}\nSTDERR:\n{build.stderr}"
            )

        env = os.environ.copy()
        env["CADL_BATCH3_FIXTURES"] = str(td_path)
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
                f"Batch 3 runtime test failed (exit {run.returncode}):\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}"
            )
        assert "ALL 4 PACKAGES VERIFIED!" in run.stdout

    print("PASS: CADL Game-Dev Batch 3 (cadl-tilemap, cadl-noise, cadl-ai, cadl-spatial)")


if __name__ == "__main__":
    main()

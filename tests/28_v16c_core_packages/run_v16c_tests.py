#!/usr/bin/env python3
"""CADL v16C Verification Suite — Official Core C-Backed Package Suite (packages/)."""

import os
import platform
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IS_WIN = platform.system() == "Windows"
CADLC = ROOT / ("cadlc_native.exe" if IS_WIN else "cadlc_native")
TEST_CADL = Path(__file__).resolve().parent / "test_core_packages.cadl"


def write_fixtures(d: Path):
    # 1. Valid glTF 2.0 JSON with 24 vertices and 4 skeletal joints
    (d / "hero_rig.gltf").write_text(
        '{\n'
        '  "asset": { "version": "2.0" },\n'
        '  "meshes": [ { "name": "Hero", "vertexCount": 24, "indexCount": 36 } ],\n'
        '  "skins": [ { "joints": [0, 1, 2, 3] } ]\n'
        '}\n',
        encoding="utf-8",
    )

    # 2. Valid 4x4 PPM P6 RGB texture
    rgb = bytes([200, 120, 60] * (4 * 4))
    (d / "albedo.ppm").write_bytes(b"P6\n4 4\n255\n" + rgb)

    # 3. Valid 44100 Hz mono 16-bit PCM WAV (4410 frames = 0.1s)
    num_frames = 4410
    data_size = num_frames * 2
    wav_hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE",
        b"fmt ", 16, 1, 1, 44100, 44100 * 2, 2, 16,
        b"data", data_size,
    )
    (d / "step.wav").write_bytes(wav_hdr + (b"\x00\x00" * num_frames))


def main():
    assert CADLC.exists(), f"Missing native compiler: {CADLC}"
    print("[v16C] Testing Official Core C-Backed Packages (cadl-assets, cadl-physics, cadl-net, cadl-ui)...")

    # Verify every package manifest exists
    for pkg in ("cadl-assets", "cadl-physics", "cadl-net", "cadl-ui"):
        toml_p = ROOT / "packages" / pkg / "cadl.toml"
        lib_p = ROOT / "packages" / pkg / "src" / "lib.cadl"
        assert toml_p.exists() and lib_p.exists(), f"Incomplete package {pkg}"

    with tempfile.TemporaryDirectory(prefix="cadl_v16c_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        write_fixtures(td_path)
        out_exe = td_path / ("test_v16c.exe" if IS_WIN else "test_v16c")

        build = subprocess.run(
            [str(CADLC), "build", str(TEST_CADL), "-o", str(out_exe), "--no-cache"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if build.returncode != 0:
            raise AssertionError(
                f"v16C build failed ({build.returncode}):\nSTDOUT:\n{build.stdout}\nSTDERR:\n{build.stderr}"
            )

        env = os.environ.copy()
        env["CADL_V16C_FIXTURES"] = str(td_path)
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
                f"v16C runtime test failed ({run.returncode}):\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}"
            )

    print("PASS: CADL v16C (cadl-assets, cadl-physics 2D+3D, cadl-net GGPO rollback, cadl-ui flexbox)")


if __name__ == "__main__":
    main()

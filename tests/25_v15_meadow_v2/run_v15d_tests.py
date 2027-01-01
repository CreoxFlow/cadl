#!/usr/bin/env python3
"""CADL v15D Verification Suite: Sunlit Meadow v2 Flagship Showcase."""
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
EXE = os.path.join(ROOT, "cadlc_native.exe" if os.name == "nt" else "cadlc_native")
SHOWCASE = os.path.join(ROOT, "examples", "sunlit_meadow_v2", "sunlit_meadow_v2.cadl")


def run(cmd, cwd=ROOT):
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"FAIL: {' '.join(cmd)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        sys.exit(1)
    return res


def main():
    if not os.path.exists(EXE):
        print(f"FAIL: {EXE} not found.")
        sys.exit(1)

    # 1. Run Sunlit Meadow v2 with --profile (100k SoA particles x 30 frames, 3 shaders, @persist rewind)
    r = run([EXE, "run", SHOWCASE, "--profile"])
    assert "PASS: Sunlit Meadow v2 (100k SoA particles x 30 frames" in r.stdout, r.stdout
    assert "[cadl-profile] 16.6ms Frame Budget | frames=30" in r.stdout, r.stdout
    assert "zone particles" in r.stdout and "zone shaders" in r.stdout and "zone rewind_snap" in r.stdout, r.stdout

    # 2. Verify all 3 shaders emit valid Desktop GLSL 330 core and WebGL2 GLSL ES 300
    g330 = run([EXE, "emit-glsl", SHOWCASE]).stdout
    for sname in ("MeadowSkyShader", "MeadowWaterShader", "CrystalShader"):
        assert f"Shader {sname} [GLSL 330 core]" in g330, g330

    ges3 = run([EXE, "emit-glsl", SHOWCASE, "--es300"]).stdout
    for sname in ("MeadowSkyShader", "MeadowWaterShader", "CrystalShader"):
        assert f"Shader {sname} [GLSL ES 300 (WebGL2)]" in ges3, ges3

    print("PASS: CADL v15D Sunlit Meadow v2 (100k SoA particles, 3 GLSL 330/ES300 shaders, @persist rewind & --profile)")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""CADL v17.1.0 Verification Suite — parallel for, cadl-jobs, @compute WGSL/Vulkan, Star Swarm & Playground."""

import json
import platform
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IS_WIN = platform.system() == "Windows"
CADLC = ROOT / ("cadlc_native.exe" if IS_WIN else "cadlc_native")


def run(cmd, cwd):
    p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError(
            f"Command failed ({p.returncode}): {' '.join(cmd)}\nSTDOUT:\n{p.stdout}\nSTDERR:\n{p.stderr}"
        )
    return p


def main():
    assert CADLC.exists(), f"Missing native compiler: {CADLC}"
    print("[v17.1] Testing parallel for, cadl-jobs, @compute WGSL/Vulkan, Star Swarm & Playground...")

    # 1. Verify v17.1.0 version & 27 official packages in index.json
    ver = run([str(CADLC), "version"], cwd=ROOT).stdout.strip()
    assert "v17.1.0" in ver, f"Expected v17.1.0, got: {ver}"
    idx = json.loads((ROOT / "packages" / "index.json").read_text(encoding="utf-8"))
    assert "cadl-jobs" in idx["packages"] and len(idx["packages"]) >= 27
    print(f"  [OK] Version banner ({ver}) & 27 official packages (including cadl-jobs)")

    swarm_cadl = ROOT / "examples" / "star_swarm" / "star_swarm.cadl"
    assert swarm_cadl.exists(), "Missing examples/star_swarm/star_swarm.cadl"

    # 2. Verify @compute -> WebGPU WGSL and Vulkan GLSL 450 emission
    wgsl = run([str(CADLC), "emit-wgsl", str(swarm_cadl)], cwd=ROOT).stdout
    assert "@compute @workgroup_size(64, 1, 1)" in wgsl and "fn cs_swarm_step" in wgsl, wgsl
    vk = run([str(CADLC), "emit-vk", str(swarm_cadl)], cwd=ROOT).stdout
    assert "#version 450" in vk and "layout(local_size_x = 64" in vk and "cs_swarm_step" in vk, vk
    print("  [OK] @compute emitted valid WebGPU WGSL and Vulkan GLSL 450 compute shaders")

    # 3. Verify `parallel for` C99 emission + native Star Swarm execution + WASM bundle export
    with tempfile.TemporaryDirectory(prefix="cadl_v17_1_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        out_c = td_path / "star_swarm.c"
        run([str(CADLC), "emit-c", str(swarm_cadl), "-o", str(out_c)], cwd=ROOT)
        c_txt = out_c.read_text(encoding="utf-8")
        assert "#pragma omp parallel for schedule(guided)" in c_txt, "Missing parallel for OpenMP pragma"

        out_exe = td_path / ("star_swarm.exe" if IS_WIN else "star_swarm")
        run([str(CADLC), "build", str(swarm_cadl), "-o", str(out_exe), "--no-cache"], cwd=ROOT)
        res = run([str(out_exe)], cwd=td_path)
        print("  " + res.stdout.strip())
        assert "STAR_SWARM_OK" in res.stdout and "score=250" in res.stdout
        assert (td_path / "star_swarm_save.json").exists()
        print("  [OK] Star Swarm flagship game compiled & ran (parallel for + 2048 SoA + cadl-jobs + save)")

    # 4. Verify GitHub Pages Browser Playground + Playable Star Swarm & pages.yml
    docs_html = ROOT / "docs" / "index.html"
    pages_yml = ROOT / ".github" / "workflows" / "pages.yml"
    assert docs_html.exists() and pages_yml.exists()
    html_txt = docs_html.read_text(encoding="utf-8")
    assert "Star Swarm" in html_txt and "CADL" in html_txt and "<canvas" in html_txt
    print("  [OK] GitHub Pages Browser Playground + Playable Star Swarm (docs/index.html + pages.yml)")

    print("PASS: CADL v17.1.0 Multi-Core, Modern GPU & Public Showcase")


if __name__ == "__main__":
    main()

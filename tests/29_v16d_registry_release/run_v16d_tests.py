#!/usr/bin/env python3
"""CADL v16D Verification Suite — Git Registry, cadl.lock, UE5 100k Swarm Demo & v16.0.0 Release."""

import ctypes
import hashlib
import json
import os
import platform
import re
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IS_WIN = platform.system() == "Windows"
CADLC = ROOT / ("cadlc_native.exe" if IS_WIN else "cadlc_native")
SWARM_SRC = ROOT / "examples" / "unreal_swarm_demo" / "swarm_100k.cadl"


def run(cmd, cwd=ROOT, env=None):
    res = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True)
    if res.returncode != 0:
        raise AssertionError(
            f"Command failed ({res.returncode}): {' '.join(map(str, cmd))}\n"
            f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )
    return res


def free_cdll(lib):
    if lib is None:
        return
    if IS_WIN:
        kernel32 = ctypes.windll.kernel32
        kernel32.FreeLibrary.argtypes = [ctypes.c_void_p]
        kernel32.FreeLibrary.restype = ctypes.c_int
        kernel32.FreeLibrary(ctypes.c_void_p(lib._handle))


def main():
    assert CADLC.exists(), f"Missing native compiler: {CADLC}"
    print("[v16D] Testing Git Registry (cadl.lock), UE5 100k Swarm Demo, CI & v16.0.0 Release...")

    # 1. Verify v16.0.0 version banner & official packages/index.json
    ver = run([str(CADLC), "version"]).stdout.strip()
    assert ("v16." in ver or "v17." in ver), f"Expected v16.x/v17.x in version banner, got: {ver}"
    idx_data = json.loads((ROOT / "packages" / "index.json").read_text(encoding="utf-8"))
    for pkg in ("cadl-gfx", "cadl-assets", "cadl-physics", "cadl-net", "cadl-ui"):
        assert pkg in idx_data["packages"], f"Missing {pkg} in packages/index.json"
    print(f"  [OK] Version banner ({ver}) & packages/index.json (5 official packages)")

    with tempfile.TemporaryDirectory(prefix="cadl_v16d_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)

        # 2. Create a real local Git package repo tagged v16.0.0
        pkg_repo = td_path / "mymath_repo"
        (pkg_repo / "src").mkdir(parents=True)
        pkg_toml = '[package]\nname = "mymath"\nversion = "1.0.0"\nentry = "src/lib.cadl"\n'
        pkg_lib = "pub fn triple_add(a: i32, b: i32) -> i32 { return (a + b) * 3; }\n"
        (pkg_repo / "cadl.toml").write_text(pkg_toml, encoding="utf-8")
        (pkg_repo / "src" / "lib.cadl").write_text(pkg_lib, encoding="utf-8")

        git_env = os.environ.copy()
        git_env["GIT_AUTHOR_NAME"] = "CADL CI"
        git_env["GIT_AUTHOR_EMAIL"] = "ci@cadl.dev"
        git_env["GIT_COMMITTER_NAME"] = "CADL CI"
        git_env["GIT_COMMITTER_EMAIL"] = "ci@cadl.dev"
        run(["git", "init"], cwd=pkg_repo, env=git_env)
        run(["git", "add", "."], cwd=pkg_repo, env=git_env)
        run(["git", "commit", "-m", "v16.0.0"], cwd=pkg_repo, env=git_env)
        run(["git", "tag", "v16.0.0"], cwd=pkg_repo, env=git_env)
        expected_commit = run(["git", "rev-parse", "HEAD"], cwd=pkg_repo, env=git_env).stdout.strip()
        expected_sha = hashlib.sha256(
            f"cadl.toml:{pkg_toml}\nsrc/lib.cadl:{pkg_lib}\n".encode("utf-8")
        ).hexdigest()

        # Create consumer CADL project and install via --git + --tag
        app_dir = td_path / "consumer_app"
        app_dir.mkdir()
        run([str(CADLC), "init"], cwd=app_dir)
        run([str(CADLC), "add", "mymath", "--git", str(pkg_repo), "--tag", "v16.0.0"], cwd=app_dir)

        toml_txt = (app_dir / "cadl.toml").read_text(encoding="utf-8")
        lock_txt = (app_dir / "cadl.lock").read_text(encoding="utf-8")
        assert 'git =' in toml_txt and 'tag = "v16.0.0"' in toml_txt, f"Bad cadl.toml:\n{toml_txt}"
        assert f'commit = "{expected_commit}"' in lock_txt, f"Missing pinned commit in cadl.lock:\n{lock_txt}"
        assert f'sha256 = "{expected_sha}"' in lock_txt, f"SHA-256 mismatch in cadl.lock:\n{lock_txt}"

        # Also test short-name lookup via local index.json
        local_idx = td_path / "local_index.json"
        local_idx.write_text(
            json.dumps({
                "packages": {
                    "mymath_idx": {"git": str(pkg_repo).replace("\\", "/"), "tag": "v16.0.0"}
                }
            }),
            encoding="utf-8",
        )
        run([str(CADLC), "add", "mymath_idx", "--index", str(local_idx)], cwd=app_dir)

        # Build & run consumer app importing the Git-installed package
        (app_dir / "src" / "main.cadl").write_text(
            'import "mymath";\n'
            'fn main() -> i32 {\n'
            '    let r = triple_add(10, 4);\n'
            '    if r != 42 { return 1; }\n'
            '    println("GIT_PKG_OK_42");\n'
            '    return 0;\n'
            '}\n',
            encoding="utf-8",
        )
        out_res = run([str(CADLC), "run", "--no-cache"], cwd=app_dir)
        assert "GIT_PKG_OK_42" in out_res.stdout, f"Unexpected app output: {out_res.stdout}"
        print(f"  [OK] Git registry + cadl.lock pinned commit ({expected_commit[:10]}) & SHA-256 verified!")

        # 3. Build & execute UE5 100,000-entity Swarm Demo DLL
        plugin_dir = td_path / "UE5Project" / "Plugins" / "CadlBridge"
        run([str(CADLC), "build", "--unreal", str(SWARM_SRC), "--out", str(plugin_dir)])
        assert (plugin_dir / "CadlBridge.uplugin").exists()
        assert (plugin_dir / "Shaders" / "Private" / "SwarmInstanced.usf").exists()
        bp_h = (plugin_dir / "Source" / "CadlBridge" / "Public" / "CadlBlueprintLibrary.h").read_text(encoding="utf-8")
        assert "Cadl_swarm_step_batch" in bp_h and "Cadl_swarm_attractor_orbit" in bp_h

        actor_cpp = (ROOT / "examples" / "unreal_swarm_demo" / "CadlSwarmActor.cpp").read_text(encoding="utf-8")
        assert "BatchUpdateInstancesTransforms" in actor_cpp and "CadlSim->RewindFrames" in actor_cpp

        dll_path = plugin_dir / "Binaries" / ("Win64" if IS_WIN else "Linux") / (
            "swarm_100k.dll" if IS_WIN else "libswarm_100k.so"
        )
        lib = ctypes.CDLL(str(dll_path))
        try:
            lib.swarm_step_batch.argtypes = [
                ctypes.c_int32, ctypes.c_float, ctypes.c_float,
                ctypes.c_float, ctypes.c_float, ctypes.c_float,
            ]
            lib.swarm_step_batch.restype = ctypes.c_float
            t0 = time.perf_counter()
            chk = lib.swarm_step_batch(100000, 0.016666, 1.25, 10.0, 25.0, -5.0)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            assert abs(chk) > 1000.0, f"Unexpected 100k swarm checksum: {chk}"
            print(f"  [OK] UE5 100,000-entity soa_pool<Boid> DLL stepped in {dt_ms:.2f} ms (checksum={chk:.1f})")
        finally:
            free_cdll(lib)
            lib = None

    # 4. Verify GitHub Actions CI Matrix covers GCC, MinGW-w64 & MSVC cl.exe
    ci_txt = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "linux-gcc" in ci_txt and "windows-mingw" in ci_txt and "windows-msvc" in ci_txt
    assert "msvc-dev-cmd" in ci_txt and "CADL_CC: cl" in ci_txt
    print("  [OK] GitHub Actions CI matrix (.github/workflows/ci.yml) verified (Linux GCC, MinGW-w64, MSVC cl.exe)")

    print("PASS: CADL v16D (Git registry, cadl.lock SHA-256, UE5 100k swarm demo, CI matrix & v16.0.0)")


if __name__ == "__main__":
    main()

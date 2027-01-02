#!/usr/bin/env python3
"""CADL All-Versions Master Quality Check (v1 -> v17.1.0).

Verifies every CADL era, compiler stage, runtime subsystem, graphics/audio engine,
and cross-version integration in one unified run.

Usage:
    python tools/qa_all_versions.py
    python tools/qa_all_versions.py --quick   # Skip duplicate debug pass in run_all.py
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
import time


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IS_WIN = (os.name == "nt")
EXE = ".exe" if IS_WIN else ""


def find_native_cadlc():
    candidates = [
        os.path.join(ROOT, f"cadlc_native{EXE}"),
        os.path.join(ROOT, "compiler_cadl", f"cadlc_native{EXE}"),
        os.path.join(ROOT, "dist", f"cadlc{EXE}"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def find_stage0_cadlc():
    for rel in ("bin/cadlc.py", "cadlc.py"):
        p = os.path.join(ROOT, rel)
        if os.path.isfile(p):
            return p
    return None


def run_cmd(cmd, cwd=None, timeout=300):
    t0 = time.perf_counter()
    try:
        p = subprocess.run(
            cmd,
            cwd=cwd or ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        dt = (time.perf_counter() - t0) * 1000.0
        return p.returncode, p.stdout, dt
    except subprocess.TimeoutExpired as e:
        dt = (time.perf_counter() - t0) * 1000.0
        out = e.stdout.decode("utf-8", errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return 124, out + "\n[TIMEOUT]", dt
    except Exception as e:
        dt = (time.perf_counter() - t0) * 1000.0
        return 1, f"[EXCEPTION] {e}", dt


class QARunner:
    def __init__(self):
        self.results = []
        self.t0 = time.perf_counter()

    def record(self, category, name, status, dt_ms, detail=""):
        self.results.append((category, name, status, dt_ms, detail))
        tag = {"PASS": "[PASS]", "FAIL": "[FAIL]", "SKIP": "[SKIP]"}[status]
        print(f"  {tag} {name:<58s} ({dt_ms:6.0f} ms)")
        if status == "FAIL" and detail:
            for line in detail.strip().splitlines()[-12:]:
                print(f"         {line}")

    def summary(self):
        passed = sum(1 for r in self.results if r[2] == "PASS")
        failed = sum(1 for r in self.results if r[2] == "FAIL")
        skipped = sum(1 for r in self.results if r[2] == "SKIP")
        total_s = time.perf_counter() - self.t0
        print("\n" + "=" * 78)
        print(f"CADL ALL-VERSIONS QA SUMMARY: {passed} PASS | {failed} FAIL | {skipped} SKIP  ({total_s:.2f}s)")
        print("=" * 78)
        if failed > 0:
            print("Failed checks:")
            for cat, name, st, _, _ in self.results:
                if st == "FAIL":
                    print(f"  - [{cat}] {name}")
        return failed == 0


def check_cadl_gfx_integrity(qa):
    t0 = time.perf_counter()
    h_path = os.path.join(ROOT, "packages", "cadl-gfx", "include", "cadl_gfx.h")
    c_path = os.path.join(ROOT, "packages", "cadl-gfx", "src", "cadl_gfx_core.c")
    l_path = os.path.join(ROOT, "packages", "cadl-gfx", "src", "lib.cadl")
    missing = [p for p in (h_path, c_path, l_path) if not os.path.isfile(p)]
    if missing:
        qa.record("Engine", "cadl-gfx files present", "FAIL", 0, f"Missing: {missing}")
        return

    h = open(h_path, encoding="utf-8", errors="replace").read()
    c = open(c_path, encoding="utf-8", errors="replace").read()
    l = open(l_path, encoding="utf-8", errors="replace").read()

    errs = []
    if ".gl_prog" in c:
        errs.append("Found broken '.gl_prog' reference in cadl_gfx_core.c (must be '.program')")
    for sym in ("gfx_use_unified_shader", "gfx_draw_profile_hud", "gfx_set_mouse_locked", "gfx_mouse_dx", "gfx_mouse_dy"):
        if sym not in h:
            errs.append(f"Missing declaration in cadl_gfx.h: {sym}")
        if sym not in c:
            errs.append(f"Missing definition in cadl_gfx_core.c: {sym}")
    for sym in ("set_mouse_locked", "mouse_dx", "mouse_dy"):
        if sym not in l:
            errs.append(f"Missing CADL wrapper in lib.cadl: {sym}")

    dt = (time.perf_counter() - t0) * 1000.0
    qa.record("Engine", "cadl-gfx API & Windows GL field audit", "PASS" if not errs else "FAIL", dt, "\n".join(errs))

    for cc in ("gcc", "clang"):
        rc, out, dt = run_cmd([cc, "-std=c99", "-Wall", "-Wextra", "-Ipackages/cadl-gfx/include", "-fsyntax-only", "packages/cadl-gfx/src/cadl_gfx_core.c"])
        if rc == 0 or "not found" not in out.lower():
            qa.record("Engine", f"cadl_gfx_core.c C99 compile check ({cc})", "PASS" if rc == 0 else "FAIL", dt, out)
            break


def check_sunlit_meadow_v1_audit(qa, stage0):
    sm_path = os.path.join(ROOT, "examples", "sunlit_meadow", "sunlit_meadow.cadl")
    if not os.path.isfile(sm_path):
        qa.record("Sunlit Meadow", "sunlit_meadow.cadl audit", "SKIP", 0)
        return
    t0 = time.perf_counter()
    src = open(sm_path, encoding="utf-8", errors="replace").read()
    errs = []
    if re.search(r"sfx_play\([^)]*,\s*0\.0\s*\)", src):
        errs.append("Found silent sfx_play(..., 0.0) call in sunlit_meadow.cadl")
    if re.search(r"sfx_play3d\([^)]*,\s*0\.0\s*\)", src):
        errs.append("Found silent sfx_play3d(..., 0.0) call in sunlit_meadow.cadl")
    if "gfx.mouse_dx()" not in src or "gfx.set_mouse_locked" not in src:
        errs.append("Missing mouse head-look wiring in sunlit_meadow.cadl")
    if "CAMERA: 1ST PERSON" not in src or "cam_mode" not in src:
        errs.append("Missing C perspective toggle in sunlit_meadow.cadl")
    dt = (time.perf_counter() - t0) * 1000.0
    qa.record("Sunlit Meadow", "Sunlit Meadow v1 audio + mouse + C-cam audit", "PASS" if not errs else "FAIL", dt, "\n".join(errs))

    if stage0:
        sm_dir = os.path.dirname(sm_path)
        with tempfile.TemporaryDirectory(prefix="cadl_qa_sm_") as td:
            out_bin = os.path.join(td, f"sunlit_meadow{EXE}")
            rc, out, dt = run_cmd([sys.executable, stage0, "build", "sunlit_meadow.cadl", "-o", out_bin, "--no-cache"], cwd=sm_dir)
            qa.record("Sunlit Meadow", "Sunlit Meadow v1 full 3D build", "PASS" if (rc == 0 and os.path.isfile(out_bin)) else "FAIL", dt, out)
        rc, out, dt = run_cmd([sys.executable, stage0, "run", "test_sunlit_meadow_headless.cadl", "--no-cache"], cwd=sm_dir)
        qa.record("Sunlit Meadow", "Sunlit Meadow v1 headless runtime test", "PASS" if rc == 0 else "FAIL", dt, out)


def check_cross_version_integration(qa, native_cadlc):
    """Compiles & runs one combined program exercising v8-v15A-v15B-v15C together."""
    if not native_cadlc:
        qa.record("Integration", "All-eras combined smoke test", "SKIP", 0, "cadlc_native not built")
        return

    code = r'''
soa struct Spark {
    pos: vec3,
    vel: vec3,
    life: f32
}

struct Uniforms {
    mvp: mat4,
    tint: vec3,
    t: f32
}

struct VIn { pos: vec3, uv: vec2 }
struct VOut { clip_pos: vec4, uv: vec2 }

@vertex
fn vs_spark(v: VIn, u: Uniforms) -> VOut {
    return VOut {
        clip_pos: u.mvp * vec4(v.pos.x, v.pos.y, v.pos.z, 1.0),
        uv: v.uv
    };
}

@fragment
fn fs_spark(v: VOut, u: Uniforms) -> vec4 {
    let c = u.tint * (0.5 + 0.5 * sin(u.t));
    return vec4(c.x, c.y, c.z, 1.0);
}

shader SparkShader {
    vertex: vs_spark,
    fragment: fs_spark
}

@persist
struct SessionState {
    frame: i32,
    score: i32,
    energy: f32
}

fn main() -> i32 {
    let t0 = time_ms();
    let pool = soa_pool<Spark>(1024);
    for i in 0..1024 {
        let fi = i as f32;
        pool.push(Spark {
            pos: vec3(fi * 0.1, 1.0, 0.0),
            vel: vec3(1.0, -0.5, 0.25),
            life: 1.0
        });
    }

    let mut st = SessionState { frame: 0, score: 10, energy: 1.0 };
    st.snapshot();

    let dt: f32 = 0.016;
    for f in 0..5 {
        profile_frame_begin();
        profile_zone_begin("soa_step");
        for pt in pool {
            let np = pt.pos + pt.vel * dt;
            let xz = np.xz;
            pt.pos = vec3(xz.x, np.y, xz.y);
            pt.life = pt.life - dt;
        }
        profile_zone_end("soa_step");
        st.frame = st.frame + 1;
        st.score = st.score + 5;
        st.energy = st.energy - 0.1;
        st.snapshot();
        profile_frame_end();
    }

    // Rewind 3 frames: frame 5 -> 2, score 35 -> 20
    let ok_rw = st.rewind(3);
    if !ok_rw || st.frame != 3 || st.score != 25 {
        println("FAIL_REWIND");
        return 1;
    }

    let elapsed = time_ms() - t0;
    if elapsed < 0.0 {
        println("FAIL_TIME");
        return 2;
    }
    println(str_concat("INTEGRATION_OK frame=", str_concat(to_str(st.frame), str_concat(" score=", to_str(st.score)))));
    return 0;
}
'''
    with tempfile.TemporaryDirectory(prefix="cadl_qa_integ_") as td:
        src_file = os.path.join(td, "qa_all_eras.cadl")
        with open(src_file, "w", encoding="utf-8") as f:
            f.write(code)

        rc, out, dt = run_cmd([native_cadlc, "run", src_file, "--profile"], cwd=td)
        ok_run = (rc == 0 and "INTEGRATION_OK frame=3 score=25" in out)
        qa.record("Integration", "All-eras combined run (SoA+Math+Shader+@persist+--profile)", "PASS" if ok_run else "FAIL", dt, out)

        rc1, out1, dt1 = run_cmd([native_cadlc, "emit-glsl", src_file], cwd=td)
        rc2, out2, dt2 = run_cmd([native_cadlc, "emit-glsl", src_file, "--es300"], cwd=td)
        ok_glsl = (rc1 == 0 and "#version 330 core" in out1 and rc2 == 0 and "#version 300 es" in out2)
        qa.record("Integration", "All-eras dual GLSL 330 core + ES 300 emission", "PASS" if ok_glsl else "FAIL", dt1 + dt2, out1 + "\n" + out2)


def main():
    ap = argparse.ArgumentParser(description="CADL All-Versions Master Quality Check (v1 -> v17.1.0)")
    ap.add_argument("--quick", action="store_true", help="Run tests/run_all.py in --release mode only (faster)")
    args = ap.parse_args()

    qa = QARunner()
    stage0 = find_stage0_cadlc()
    native = find_native_cadlc()

    print("=" * 78)
    print("  CADL ALL-VERSIONS MASTER QUALITY CHECK (v1 -> v17.1.0)")
    print("=" * 78)
    print(f"  Repo root   : {ROOT}")
    print(f"  Stage-0     : {stage0 or 'NOT FOUND'}")
    print(f"  Native v15  : {native or 'NOT FOUND'}")
    print()

    print("[1/5] Toolchain, Version Banner & Packaging")
    if native:
        rc, out, dt = run_cmd([native, "--version"])
        qa.record("Toolchain", "Native compiler reports v17.1.0", "PASS" if (rc == 0 and "17.1.0" in out) else "FAIL", dt, out)
    else:
        qa.record("Toolchain", "Native compiler binary present", "FAIL", 0, "Build cadlc_native first")

    if stage0:
        rc, out, dt = run_cmd([sys.executable, stage0, "doctor"])
        qa.record("Toolchain", "Stage-0 cadlc doctor", "PASS" if (rc == 0 and "PASS" in out) else "FAIL", dt, out)

    if IS_WIN:
        tcc = os.path.join(ROOT, "tools", "tcc", "tcc.exe")
        qa.record("Toolchain", "Bundled TinyCC (tools/tcc/tcc.exe) present", "PASS" if os.path.isfile(tcc) else "SKIP", 0)
        setup_exe = os.path.join(ROOT, "dist", "cadl-setup.exe")
        if os.path.isfile(setup_exe):
            kb = os.path.getsize(setup_exe) / 1024.0
            qa.record("Toolchain", f"Windows installer dist/cadl-setup.exe ({kb:.0f} KB)", "PASS" if kb > 500 else "FAIL", 0)
        else:
            qa.record("Toolchain", "Windows installer dist/cadl-setup.exe", "SKIP", 0)

    print("\n[2/5] cadl-gfx Engine & Sunlit Meadow v1")
    check_cadl_gfx_integrity(qa)
    check_sunlit_meadow_v1_audit(qa, stage0)

    print("\n[3/5] Core & Legacy Suites (v1 -> v14C, LSP, Hot-Reload, Bootstrap)")
    run_all = os.path.join(ROOT, "tests", "run_all.py")
    has_legacy = os.path.isdir(os.path.join(ROOT, "tests", "01_chan_task"))
    if os.path.isfile(run_all) and stage0 and has_legacy:
        cmd = [sys.executable, run_all, "--cadlc", stage0]
        if args.quick:
            cmd.append("--release")
        rc, out, dt = run_cmd(cmd, timeout=600)
        m = re.search(r"Summary:\s*(.+)", out)
        label = f"tests/run_all.py ({m.group(1)})" if m else "tests/run_all.py (v1 -> v15 + LSP)"
        qa.record("Core v1-v15", label, "PASS" if rc == 0 else "FAIL", dt, out)
    else:
        for label, rel in [
            ("v13C Self-Hosting Bootstrap (Stage 1->2->3)", "tests/18_v13_bootstrap/run_v13_3c_bootstrap.py"),
            ("v14A Self-Hosting Parity & Cache", "tests/19_v14_selfhost_parity/run_v14a_tests.py"),
            ("v14B Web/WASM Export", "tests/20_v14_web_wasm/run_v14b_web_tests.py"),
            ("v14C Project & Package System", "tests/21_v14_project_pkg/run_v14c_project_tests.py"),
        ]:
            sp = os.path.join(ROOT, rel)
            if os.path.isfile(sp):
                rc, out, dt = run_cmd([sys.executable, sp], cwd=os.path.dirname(sp))
                qa.record("Core v13-v14", label, "PASS" if rc == 0 else "FAIL", dt, out)

    print("\n[4/5] CADL v15-v16 Suites (v15A Math/SoA, v15B Shaders, v15C @persist, v15D Meadow v2)")
    v15_suites = [
        ("v15A First-Class Math, Swizzles, Auto-SIMD SoA & bench", "tests/22_v15_math_soa/run_v15a_tests.py"),
        ("v15B Unified @vertex/@fragment & GLSL 330/ES300", "tests/23_v15_shaders/run_v15b_tests.py"),
        ("v15C @persist Rewind, #line & --profile HUD", "tests/24_v15_persist_debug/run_v15c_tests.py"),
        ("v15D Sunlit Meadow v2 Showcase (100k SoA)", "tests/25_v15_meadow_v2/run_v15d_tests.py"),
        ("v16A MSVC/Clang Parity, @export C ABI & C++17 Host", "tests/26_v16a_c_abi_msvc/run_v16a_tests.py"),
        ("v16B Unreal Engine 5 Bridge & HLSL/.usf Backend", "tests/27_v16b_unreal_bridge/run_v16b_tests.py"),
        ("v16C Official Core C-Backed Packages (assets/physics/net/ui)", "tests/28_v16c_core_packages/run_v16c_tests.py"),
        ("v16D Git Registry, cadl.lock, UE5 100k Swarm & CI", "tests/29_v16d_registry_release/run_v16d_tests.py"),
        ("v16.1 Game-Dev Batch 1 (input/camera/scene/save)", "tests/30_gamedev_batch1/run_batch1_tests.py"),
        ("v16.1 Game-Dev Batch 2 (tween/particles/anim/debug)", "tests/31_gamedev_batch2/run_batch2_tests.py"),
        ("v16.1 Game-Dev Batch 3 (tilemap/noise/ai/spatial)", "tests/32_gamedev_batch3/run_batch3_tests.py"),
        ("v16.1 Game-Dev Batch 4 (dialogue/synth/pack/achievements)", "tests/33_gamedev_batch4/run_batch4_tests.py"),
        ("v16.1 Systems & Web Batch (crypto/http/ws/sqlite/cli)", "tests/34_systems_web_batch/run_sysweb_tests.py"),
        ("v16.1 Starter Template (cadlc new --template game)", "tests/35_v16_1_template_game/run_template_test.py"),
        ("v17.0 DX Leap (Rust diagnostics, cadlc doc, cadlc fmt, LSP v2)", "tests/36_v17_dx_lsp_doc/run_v17_tests.py"),
        ("v17.1 Multi-Core parallel for, @compute WGSL/Vulkan & Star Swarm", "tests/37_v17_1_multicore_gpu_showcase/run_v17_1_tests.py"),
    ]
    for label, rel in v15_suites:
        sp = os.path.join(ROOT, rel)
        if os.path.isfile(sp):
            rc, out, dt = run_cmd([sys.executable, sp], cwd=os.path.dirname(sp))
            qa.record("v15.0.0", label, "PASS" if rc == 0 else "FAIL", dt, out)
        else:
            qa.record("v15.0.0", label, "FAIL", 0, f"Missing suite: {rel}")

    print("\n[5/5] Cross-Version Integration Smoke Test")
    check_cross_version_integration(qa, native)

    ok = qa.summary()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

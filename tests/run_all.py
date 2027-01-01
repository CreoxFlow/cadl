#!/usr/bin/env python3
"""Unified CADL v10.0.0 Regression Test Runner."""
import argparse
import os
import subprocess
import sys
import tempfile
import time


def run_cmd(cmd, cwd=None):
    t0 = time.perf_counter()
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    dt = (time.perf_counter() - t0) * 1000.0
    return p.returncode, p.stdout, dt


def cadlc_cmd(cadlc_path, *args):
    if cadlc_path.endswith(".py"):
        return [sys.executable, cadlc_path] + list(args)
    return [cadlc_path] + list(args)


def main():
    ap = argparse.ArgumentParser(description="Run all CADL v10.0.0 regression tests")
    ap.add_argument("--cadlc", default="", help="Path to cadlc.py or standalone cadlc binary")
    ap.add_argument("--release", action="store_true", help="Run positive tests in release mode")
    ap.add_argument("--debug", action="store_true", help="Run positive tests in --debug mode")
    ap.add_argument("--sanitize", action="store_true", help="Run positive tests in --debug --sanitize mode (Linux/macOS)")
    args = ap.parse_args()

    tests_root = os.path.dirname(os.path.abspath(__file__))
    default_bin = os.path.abspath(os.path.join(tests_root, "..", "bin", "cadlc.py"))
    default_root = os.path.abspath(os.path.join(tests_root, "..", "cadlc.py"))
    cadlc = os.path.abspath(args.cadlc) if args.cadlc else (default_bin if os.path.isfile(default_bin) else default_root)
    if not os.path.isfile(cadlc):
        print(f"ERROR: cadlc not found at {cadlc}", file=sys.stderr)
        sys.exit(1)

    modes = []
    if args.release:
        modes.append(("release", []))
    if args.debug:
        modes.append(("debug", ["--debug"]))
    if args.sanitize:
        modes.append(("sanitize", ["--debug", "--sanitize"]))
    if not modes:
        modes = [("release", []), ("debug", ["--debug"])]

    positive_tests = [
        ("01_chan_task", "test_chan_task.cadl"),
        ("02_stdlib_3d", "test_stdlib_3d.cadl"),
        ("03_phase1_ergonomics", "test_phase1_v85.cadl"),
        ("04_phase2_modules", "test_modules_v86.cadl"),
        ("05_phase3_3d_capsule_pbr", "test_phase3_v87.cadl"),
        ("06_phase4_gltf_hud", "test_phase4_v88.cadl"),
        ("08_v10_ownership", "test_ownership_v101.cadl"),
        ("09_v10_c_interop", "test_c_interop_v102.cadl"),
        ("11_v10_skinned_raycast_ui", "test_v104_engine.cadl"),
        ("12_v11_generics_result", "test_generics_result_v11.cadl"),
        ("13_v11_pool_escape", "test_pool_escape_v11.cadl"),
        ("14_v12_cadl_gfx", "test_cadl_gfx_headless.cadl"),
        ("16_everyday_stdlib", "test_everyday_stdlib.cadl"),
        ("14_v13_stdlib", "test_selfhost_stdlib.cadl"),
        ("../examples/sunlit_meadow", "test_sunlit_meadow_headless.cadl"),
    ]

    negative_tests = [
        ("03_phase1_ergonomics", "neg_arr_len_mismatch.cadl"),
        ("03_phase1_ergonomics", "neg_bad_fstr_spec.cadl"),
        ("03_phase1_ergonomics", "neg_fstr_spec_type.cadl"),
        ("03_phase1_ergonomics", "neg_unknown_label.cadl"),
        ("04_phase2_modules", "neg_missing_from.cadl"),
        ("04_phase2_modules", "neg_missing_ns.cadl"),
        ("04_phase2_modules", "neg_priv_const_ns.cadl"),
        ("04_phase2_modules", "neg_priv_fn_ns.cadl"),
        ("04_phase2_modules", "neg_priv_from.cadl"),
        ("08_v10_ownership", "neg_branch_maybe_moved.cadl"),
        ("08_v10_ownership", "neg_defer_double_free.cadl"),
        ("08_v10_ownership", "neg_double_free.cadl"),
        ("08_v10_ownership", "neg_double_join_task.cadl"),
        ("08_v10_ownership", "neg_loop_move_outer.cadl"),
        ("08_v10_ownership", "neg_return_with_defer_free.cadl"),
        ("08_v10_ownership", "neg_send_closed_chan.cadl"),
        ("08_v10_ownership", "neg_use_after_free.cadl"),
        ("08_v10_ownership", "neg_use_after_move_into_struct.cadl"),
        ("08_v10_ownership", "neg_use_after_move_map.cadl"),
        ("08_v10_ownership", "neg_use_after_move_struct.cadl"),
        ("08_v10_ownership", "neg_use_after_move_vec.cadl"),
        ("09_v10_c_interop", "neg_c_missing_header.cadl"),
        ("09_v10_c_interop", "neg_c_type_mismatch.cadl"),
        ("12_v11_generics_result", "neg_non_exhaustive_option.cadl"),
        ("12_v11_generics_result", "neg_non_exhaustive_result.cadl"),
        ("12_v11_generics_result", "neg_non_exhaustive_guarded_option.cadl"),
        ("12_v11_generics_result", "neg_try_in_non_result_fn.cadl"),
        ("12_v11_generics_result", "neg_try_err_type_mismatch.cadl"),
        ("12_v11_generics_result", "neg_try_option_in_result_fn.cadl"),
        ("13_v11_pool_escape", "neg_escape_stack_addr.cadl"),
        ("13_v11_pool_escape", "neg_escape_stack_ref_indirect.cadl"),
        ("13_v11_pool_escape", "neg_escape_arena_pool.cadl"),
        ("13_v11_pool_escape", "neg_spawn_capture_vec.cadl"),
        ("13_v11_pool_escape", "neg_spawn_capture_pool.cadl"),
        ("13_v11_pool_escape", "neg_spawn_mutate_outer.cadl"),
        ("13_v11_pool_escape", "neg_pool_use_after_free.cadl"),
    ]

    compile_only_demos = [
        ("05_phase3_3d_capsule_pbr", "demo_3d_v87.cadl"),
        ("06_phase4_gltf_hud", "demo_gltf_hud_v88.cadl"),
        ("11_v10_skinned_raycast_ui", "demo_v104_3d_ui_raycast.cadl"),
        ("14_v12_cadl_gfx", "demo_cadl_gfx_scene.cadl"),
        ("../examples/sunlit_meadow", "sunlit_meadow.cadl"),
    ]

    passed = 0
    failed = 0
    t_start = time.perf_counter()

    def report(label, ok, dt_ms, out=""):
        nonlocal passed, failed
        if ok:
            passed += 1
            print(f"  [PASS] {label:<54s} ({dt_ms:6.0f} ms)")
        else:
            failed += 1
            print(f"  [FAIL] {label:<54s} ({dt_ms:6.0f} ms)")
            for line in out.strip().splitlines()[-12:]:
                print(f"         {line}")

    print(f"=== CADL v10.0.0 Unified Test Suite ({cadlc}) ===")

    # 1. Doctor check
    rc, out, dt = run_cmd(cadlc_cmd(cadlc, "doctor"))
    report("toolchain: cadlc doctor", rc == 0 and "PASS" in out, dt, out)

    # 2. Positive runtime suites
    for mode_name, extra in modes:
        for folder, fn in positive_tests:
            cwd = os.path.join(tests_root, folder)
            rc, out, dt = run_cmd(cadlc_cmd(cadlc, "run", fn, "--no-cache") + extra, cwd=cwd)
            report(f"{folder}/{fn} [{mode_name}]", rc == 0, dt, out)

    # 3. Negative compile-error suites
    for folder, fn in negative_tests:
        cwd = os.path.join(tests_root, folder)
        rc, out, dt = run_cmd(cadlc_cmd(cadlc, "check", fn), cwd=cwd)
        report(f"{folder}/{fn} [expect-error]", rc != 0, dt, out)

    # 4. 3D Demo compile checks
    with tempfile.TemporaryDirectory(prefix="cadl_demo_build_") as td:
        for folder, fn in compile_only_demos:
            cwd = os.path.join(tests_root, folder)
            out_bin = os.path.join(td, os.path.splitext(fn)[0] + (".exe" if os.name == "nt" else ""))
            rc, out, dt = run_cmd(cadlc_cmd(cadlc, "build", fn, "-o", out_bin, "--no-cache"), cwd=cwd)
            report(f"{folder}/{fn} [build]", rc == 0 and os.path.isfile(out_bin), dt, out)

    # 5. Phase 3 incremental .o cache + PCH + live hot-reload suite
    v103_dir = os.path.join(tests_root, "10_v10_incremental_hotreload")
    v103_script = os.path.join(v103_dir, "run_v103_tests.py")
    rc, out, dt = run_cmd([sys.executable, v103_script, cadlc], cwd=v103_dir)
    report("10_v10_incremental_hotreload/run_v103_tests.py", rc == 0, dt, out)

    # 5b. CADL v12 Phase 2B live shader & struct-safe hot-reload suite
    v12_2b_dir = os.path.join(tests_root, "15_v12_hotreload_v2")
    v12_2b_script = os.path.join(v12_2b_dir, "run_v12_2b_tests.py")
    v12_2b_cmd = [sys.executable, v12_2b_script, cadlc]
    if args.sanitize:
        v12_2b_cmd.append("--sanitize")
    rc, out, dt = run_cmd(v12_2b_cmd, cwd=v12_2b_dir)
    report("15_v12_hotreload_v2/run_v12_2b_tests.py", rc == 0, dt, out)

    # 5c. CADL v13 Phase 3A rustc-grade diagnostics snapshot & zero-GCC-leak suite
    v13_3a_dir = os.path.join(tests_root, "17_v13_diagnostics")
    v13_3a_script = os.path.join(v13_3a_dir, "run_v13_3a_tests.py")
    rc, out, dt = run_cmd([sys.executable, v13_3a_script, cadlc], cwd=v13_3a_dir)
    report("17_v13_diagnostics/run_v13_3a_tests.py [diag]", rc == 0, dt, out)

    # 5d. CADL v13 Phase 3C self-hosting Stage-1 -> Stage-2 -> Stage-3 bootstrap suite
    v13_3c_dir = os.path.join(tests_root, "18_v13_bootstrap")
    v13_3c_script = os.path.join(v13_3c_dir, "run_v13_3c_bootstrap.py")
    rc, out, dt = run_cmd([sys.executable, v13_3c_script, cadlc], cwd=v13_3c_dir)
    report("18_v13_bootstrap/run_v13_3c_bootstrap.py [bootstrap]", rc == 0, dt, out)

    # 5e. CADL v14A self-hosting parity (generics, impl, Option/Result/match/?, C interop, incremental cache)
    v14a_dir = os.path.join(tests_root, "19_v14_selfhost_parity")
    v14a_script = os.path.join(v14a_dir, "run_v14a_tests.py")
    rc, out, dt = run_cmd([sys.executable, v14a_script, cadlc], cwd=v14a_dir)
    report("19_v14_selfhost_parity/run_v14a_tests.py [v14a-parity]", rc == 0, dt, out)

    # 5f. CADL v14B Web/WASM export (Stage-0 + native --web)
    v14b_dir = os.path.join(tests_root, "20_v14_web_wasm")
    v14b_script = os.path.join(v14b_dir, "run_v14b_web_tests.py")
    rc, out, dt = run_cmd([sys.executable, v14b_script, cadlc], cwd=v14b_dir)
    report("20_v14_web_wasm/run_v14b_web_tests.py [v14b-web]", rc == 0, dt, out)

    # 5g. CADL v14C Project & Package System (cadl.toml, init/new, test, fmt, add --path)
    v14c_dir = os.path.join(tests_root, "21_v14_project_pkg")
    v14c_script = os.path.join(v14c_dir, "run_v14c_project_tests.py")
    rc, out, dt = run_cmd([sys.executable, v14c_script, cadlc], cwd=v14c_dir)
    report("21_v14_project_pkg/run_v14c_project_tests.py [v14c-project]", rc == 0, dt, out)

    # 5h. CADL v15A-v15D suites (first-class math/SoA, unified GLSL shaders, @persist rewind, Meadow v2)
    for v15_folder, v15_script, v15_tag in [
        ("22_v15_math_soa", "run_v15a_tests.py", "v15a-math-soa"),
        ("23_v15_shaders", "run_v15b_tests.py", "v15b-shaders"),
        ("24_v15_persist_debug", "run_v15c_tests.py", "v15c-persist"),
        ("25_v15_meadow_v2", "run_v15d_tests.py", "v15d-meadow-v2"),
        ("26_v16a_c_abi_msvc", "run_v16a_tests.py", "v16a-c-abi-msvc"),
        ("27_v16b_unreal_bridge", "run_v16b_tests.py", "v16b-unreal-bridge"),
        ("28_v16c_core_packages", "run_v16c_tests.py", "v16c-core-packages"),
        ("29_v16d_registry_release", "run_v16d_tests.py", "v16d-registry-release"),
    ]:
        v15_dir = os.path.join(tests_root, v15_folder)
        v15_path = os.path.join(v15_dir, v15_script)
        if os.path.isfile(v15_path):
            rc, out, dt = run_cmd([sys.executable, v15_path], cwd=v15_dir)
            report(f"{v15_folder}/{v15_script} [{v15_tag}]", rc == 0, dt, out)

    # 6. LSP end-to-end test suite
    lsp_script = os.path.join(tests_root, "07_phase5_lsp", "test_lsp_v89.py")
    rc, out, dt = run_cmd([sys.executable, lsp_script, cadlc])
    report("07_phase5_lsp/test_lsp_v89.py [lsp]", rc == 0, dt, out)

    total_s = time.perf_counter() - t_start
    print("-" * 74)
    print(f"Summary: {passed} passed, {failed} failed in {total_s:.2f}s")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()

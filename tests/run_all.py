#!/usr/bin/env python3
"""Unified CADL v9.0.0 Regression Test Runner."""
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


def main():
    ap = argparse.ArgumentParser(description="Run all CADL regression tests")
    ap.add_argument("--cadlc", default="", help="Path to cadlc.py (defaults to ../cadlc.py)")
    ap.add_argument("--release", action="store_true", help="Run positive tests in release mode")
    ap.add_argument("--debug", action="store_true", help="Run positive tests in --debug mode")
    ap.add_argument("--sanitize", action="store_true", help="Run positive tests in --debug --sanitize mode (Linux/macOS)")
    args = ap.parse_args()

    tests_root = os.path.dirname(os.path.abspath(__file__))
    default_bin = os.path.abspath(os.path.join(tests_root, "..", "bin", "cadlc.py"))
    default_root = os.path.abspath(os.path.join(tests_root, "..", "cadlc.py"))
    cadlc = os.path.abspath(args.cadlc) if args.cadlc else (default_bin if os.path.isfile(default_bin) else default_root)
    if not os.path.isfile(cadlc):
        print(f"ERROR: cadlc.py not found at {cadlc}", file=sys.stderr)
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
    ]

    compile_only_demos = [
        ("05_phase3_3d_capsule_pbr", "demo_3d_v87.cadl"),
        ("06_phase4_gltf_hud", "demo_gltf_hud_v88.cadl"),
    ]

    passed = 0
    failed = 0
    t_start = time.perf_counter()

    def report(label, ok, dt_ms, out=""):
        nonlocal passed, failed
        if ok:
            passed += 1
            print(f"  [PASS] {label:<48s} ({dt_ms:6.0f} ms)")
        else:
            failed += 1
            print(f"  [FAIL] {label:<48s} ({dt_ms:6.0f} ms)")
            for line in out.strip().splitlines()[-12:]:
                print(f"         {line}")

    print(f"=== CADL Unified Test Suite ({cadlc}) ===")

    # 1. Doctor check
    rc, out, dt = run_cmd([sys.executable, cadlc, "doctor"])
    report("toolchain: cadlc doctor", rc == 0 and "PASS" in out, dt, out)

    # 2. Positive runtime suites
    for mode_name, extra in modes:
        for folder, fn in positive_tests:
            cwd = os.path.join(tests_root, folder)
            rc, out, dt = run_cmd([sys.executable, cadlc, "run", fn, "--no-cache"] + extra, cwd=cwd)
            report(f"{folder}/{fn} [{mode_name}]", rc == 0, dt, out)

    # 3. Negative compile-error suites
    for folder, fn in negative_tests:
        cwd = os.path.join(tests_root, folder)
        rc, out, dt = run_cmd([sys.executable, cadlc, "check", fn], cwd=cwd)
        report(f"{folder}/{fn} [expect-error]", rc != 0, dt, out)

    # 4. 3D Demo compile checks
    with tempfile.TemporaryDirectory(prefix="cadl_demo_build_") as td:
        for folder, fn in compile_only_demos:
            cwd = os.path.join(tests_root, folder)
            out_bin = os.path.join(td, os.path.splitext(fn)[0] + (".exe" if os.name == "nt" else ""))
            rc, out, dt = run_cmd([sys.executable, cadlc, "build", fn, "-o", out_bin, "--no-cache"], cwd=cwd)
            report(f"{folder}/{fn} [build]", rc == 0 and os.path.isfile(out_bin), dt, out)

    # 5. LSP end-to-end test suite
    lsp_script = os.path.join(tests_root, "07_phase5_lsp", "test_lsp_v89.py")
    rc, out, dt = run_cmd([sys.executable, lsp_script, cadlc])
    report("07_phase5_lsp/test_lsp_v89.py [lsp]", rc == 0, dt, out)

    total_s = time.perf_counter() - t_start
    print("-" * 68)
    print(f"Summary: {passed} passed, {failed} failed in {total_s:.2f}s")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()

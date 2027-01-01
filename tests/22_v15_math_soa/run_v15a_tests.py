#!/usr/bin/env python3
"""CADL v15A Verification Suite: First-Class Math, Swizzling, Auto-SIMD SoA & Native Bench."""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
EXE = os.path.join(ROOT, "cadlc_native.exe" if os.name == "nt" else "cadlc_native")
TEST_FILE = os.path.join(ROOT, "tests", "22_v15_math_soa", "test_v15a_math_soa.cadl")


def run(cmd, cwd=ROOT, expect_ok=True):
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if expect_ok and res.returncode != 0:
        print(f"FAIL: {' '.join(cmd)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        sys.exit(1)
    return res


def main():
    if not os.path.exists(EXE):
        print(f"FAIL: {EXE} not found. Build cadlc_native first.")
        sys.exit(1)

    # 1. Run full v15A math, swizzle, mat4/quat, timers & soa_pool<T> test
    r1 = run([EXE, "run", TEST_FILE, "--no-cache"])
    assert "PASS: v15A math, swizzles, mat4/quat, timers & soa_pool<T>" in r1.stdout, r1.stdout

    # 2. Verify emitted C99 contains restrict-qualified SoA pointers & GCC ivdep
    with tempfile.TemporaryDirectory() as td:
        c_out = os.path.join(td, "v15a_check.c")
        run([EXE, "emit-c", TEST_FILE, "-o", c_out])
        c_src = open(c_out, "r", encoding="utf-8").read()
        assert ("float * CADL_RESTRICT _soa_" in c_src or "float * restrict _soa_" in c_src), "Missing restrict-qualified SoA pointers in emitted C"
        assert ("CADL_IVDEP" in c_src or "#pragma GCC ivdep" in c_src), "Missing #pragma GCC ivdep hint in emitted C"
        assert "cadl_aligned_alloc" in c_src, "Missing 32-byte aligned allocator in emitted C"

        # 3. Verify invalid swizzle triggers E0204 compile-time error
        bad_cadl = os.path.join(td, "bad_swizzle.cadl")
        with open(bad_cadl, "w", encoding="utf-8") as f:
            f.write("fn main() -> i32 {\n    let v = vec2(1.0, 2.0);\n    let z = v.z;\n    return 0;\n}\n")
        r_bad = run([EXE, "check", bad_cadl], expect_ok=False)
        combined = r_bad.stdout + r_bad.stderr
        assert r_bad.returncode != 0 and "E0204" in combined and "Invalid swizzle" in combined, combined

    # 4. Verify cadlc_native bench subcommand
    r_bench = run([EXE, "bench", TEST_FILE, "--runs", "2"])
    assert "[cadlc bench]" in r_bench.stdout and "runs=2" in r_bench.stdout, r_bench.stdout

    print("PASS: CADL v15A (first-class math, swizzles, E0204 check, auto-SIMD SoA codegen & bench)")


if __name__ == "__main__":
    main()

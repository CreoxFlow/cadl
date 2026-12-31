#!/usr/bin/env python3
"""CADL v14A Self-Hosting Parity & Incremental Cache Verification Suite."""
import os
import subprocess
import sys
import tempfile
import time


def run(cmd, cwd):
    t0 = time.perf_counter()
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return res.returncode, res.stdout, res.stderr, dt_ms


def main():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    cadlc_py = sys.argv[1] if len(sys.argv) > 1 else os.path.join(repo_root, "bin", "cadlc.py")
    exe_ext = ".exe" if os.name == "nt" else ""
    compiler_entry = os.path.join(repo_root, "compiler_cadl", "main.cadl")
    parity_test = os.path.join(repo_root, "tests", "19_v14_selfhost_parity", "test_v14a_parity.cadl")

    with tempfile.TemporaryDirectory(prefix="cadl_v14a_") as tmp:
        stage1 = os.path.join(tmp, f"cadlc_stage1{exe_ext}")
        stage2 = os.path.join(tmp, f"cadlc_stage2{exe_ext}")

        # 1. Build Stage-1 & Stage-2 native compilers
        rc, out, err, _ = run([sys.executable, cadlc_py, "build", compiler_entry, "-o", stage1, "--no-cache"], repo_root)
        assert rc == 0, f"Stage-1 build failed:\n{out}\n{err}"
        rc, out, err, _ = run([stage1, "build", compiler_entry, "-o", stage2, "--no-cache"], repo_root)
        assert rc == 0, f"Stage-2 build failed:\n{out}\n{err}"

        # 2. Cold run of v14A parity test (--no-cache)
        rc, out, err, cold_ms = run([stage2, "run", parity_test, "--no-cache"], repo_root)
        assert rc == 0 and "PASS: CADL v14A self-hosting parity" in out, f"v14A parity test failed:\n{out}\n{err}"

        # 3. Warm incremental cache hit run
        rc, out, err, warm_ms = run([stage2, "run", parity_test], repo_root)
        assert rc == 0 and "PASS: CADL v14A self-hosting parity" in out, f"v14A warm cache run failed:\n{out}\n{err}"
        assert warm_ms < cold_ms, f"Expected cache hit ({warm_ms:.1f}ms) to beat cold build ({cold_ms:.1f}ms)"

        # 4. Non-exhaustive match diagnostic check (E0315)
        bad_match = os.path.join(tmp, "bad_match.cadl")
        with open(bad_match, "w", encoding="utf-8") as f:
            f.write('fn main() -> i32 { let o = Some(1); match o { Some(v) => { println(v); } } return 0; }\n')
        rc, out, err, _ = run([stage2, "check", bad_match], repo_root)
        assert rc != 0 and "error[E0315]" in err, f"Expected E0315 on non-exhaustive match, got rc={rc}\n{err}"

        print(f"PASS: CADL v14A self-hosting parity + incremental cache (cold={cold_ms:.0f}ms, warm={warm_ms:.0f}ms, E0315 ok)")


if __name__ == "__main__":
    main()

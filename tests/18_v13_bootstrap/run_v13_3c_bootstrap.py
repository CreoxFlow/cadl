#!/usr/bin/env python3
"""CADL v13 Phase 3C — Self-Hosting Stage-1 -> Stage-2 -> Stage-3 Fixed-Point Bootstrap Suite."""
import os
import subprocess
import sys
import tempfile


def run(cmd, cwd):
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return res.returncode, res.stdout, res.stderr


def main():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    cadlc_py = sys.argv[1] if len(sys.argv) > 1 else os.path.join(repo_root, "bin", "cadlc.py")
    exe_ext = ".exe" if os.name == "nt" else ""
    compiler_entry = os.path.join(repo_root, "compiler_cadl", "main.cadl")
    stdlib_test = os.path.join(repo_root, "tests", "14_v13_stdlib", "test_selfhost_stdlib.cadl")

    with tempfile.TemporaryDirectory(prefix="cadl_v13_3c_") as tmp:
        stage1 = os.path.join(tmp, f"cadlc_stage1{exe_ext}")
        stage2 = os.path.join(tmp, f"cadlc_stage2{exe_ext}")
        stage2_c = os.path.join(tmp, "stage2.c")
        stage3_c = os.path.join(tmp, "stage3.c")

        # 1. Stage-0 -> Stage-1
        rc, out, err = run([sys.executable, cadlc_py, "build", compiler_entry, "-o", stage1, "--no-cache"], repo_root)
        assert rc == 0, f"Stage-1 build failed:\n{out}\n{err}"

        # 2. Stage-1 -> Stage-2 (self-hosted compiler compiles itself!)
        rc, out, err = run([stage1, "build", compiler_entry, "-o", stage2], repo_root)
        assert rc == 0, f"Stage-2 bootstrap build failed:\n{out}\n{err}"

        # 3. Stage-2 -> Stage-3 Fixed-Point (stage2.c == stage3.c byte-for-byte)
        rc, out, err = run([stage1, "emit-c", compiler_entry, "-o", stage2_c], repo_root)
        assert rc == 0, f"Stage-1 emit-c failed:\n{out}\n{err}"
        rc, out, err = run([stage2, "emit-c", compiler_entry, "-o", stage3_c], repo_root)
        assert rc == 0, f"Stage-2 emit-c failed:\n{out}\n{err}"

        with open(stage2_c, "rb") as f2, open(stage3_c, "rb") as f3:
            b2 = f2.read()
            b3 = f3.read()
        assert b2 == b3 and len(b2) > 50000, f"Fixed-point mismatch! len(stage2.c)={len(b2)}, len(stage3.c)={len(b3)}"

        # 4. Stage-2 compiles & runs the Phase 3B self-hosting stdlib suite natively
        rc, out, err = run([stage2, "run", stdlib_test], repo_root)
        assert rc == 0 and "PASS: CADL v13 Phase 3B" in out, f"Stage-2 stdlib run failed:\n{out}\n{err}"

        # 5. Stage-2 diagnostic checks (lexer, typecheck, ownership)
        diag_cases = [
            ("E0002", 'fn main() -> i32 { let s = "unterminated\n return 0; }'),
            ("E0201", 'fn main() -> i32 { return nope; }'),
            ("E0202", 'fn main() -> i32 { bogus_fn(1); return 0; }'),
            ("E0301", 'fn main() -> i32 { let x: i32 = "hello"; return x; }'),
            ("E0401", 'fn main() -> i32 { let a = vec<i32>(); let b = a; a.push(1); return 0; }'),
            ("E0403", 'fn main() -> i32 { let a = vec<i32>(); free(a); free(a); return 0; }'),
        ]
        for code, src in diag_cases:
            bad_path = os.path.join(tmp, f"bad_{code}.cadl")
            with open(bad_path, "w", encoding="utf-8") as bf:
                bf.write(src)
            rc, out, err = run([stage2, "check", bad_path], repo_root)
            assert rc != 0 and f"error[{code}]" in err, f"Expected error[{code}], got rc={rc}\n{err}"

        print(f"PASS: CADL v13 Phase 3C self-hosting bootstrap (Stage-1 -> Stage-2 -> Stage-3 fixed-point: {len(b2)} bytes, stdlib + 6 diagnostics)")


if __name__ == "__main__":
    main()

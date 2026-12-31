#!/usr/bin/env python3
"""CADL v14C Project & Package System (cadl.toml + init/new/build/run/test/fmt/add) Verification Suite."""
import os
import shutil
import subprocess
import sys
import tempfile


def run(cmd, cwd, env=None):
    res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    return res.returncode, res.stdout, res.stderr


def main():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    cadlc_py = sys.argv[1] if len(sys.argv) > 1 else os.path.join(repo_root, "bin", "cadlc.py")
    exe_ext = ".exe" if os.name == "nt" else ""
    compiler_entry = os.path.join(repo_root, "compiler_cadl", "main.cadl")
    runtime_hdr = os.path.join(repo_root, "compiler_cadl", "runtime_c99.h")

    with tempfile.TemporaryDirectory(prefix="cadl_v14c_proj_") as tmp:
        # Build Stage-1 -> Stage-2 native compiler so we test the real self-hosted binary
        stage1 = os.path.join(tmp, f"cadlc_stage1{exe_ext}")
        stage2 = os.path.join(tmp, f"cadlc_native{exe_ext}")
        shutil.copy2(runtime_hdr, os.path.join(tmp, "runtime_c99.h"))

        rc, out, err = run([sys.executable, cadlc_py, "build", compiler_entry, "-o", stage1, "--no-cache"], repo_root)
        assert rc == 0, f"Stage-1 build failed:\n{out}\n{err}"

        rc, out, err = run([stage1, "build", compiler_entry, "-o", stage2, "--no-cache"], repo_root)
        assert rc == 0, f"Stage-2 build failed:\n{out}\n{err}"

        # 1. cadlc_native new my_app
        rc, out, err = run([stage2, "new", "my_app"], tmp)
        assert rc == 0, f"cadlc_native new failed:\n{out}\n{err}"
        app_dir = os.path.join(tmp, "my_app")
        for rel in ("cadl.toml", os.path.join("src", "main.cadl"), os.path.join("src", "utils.cadl"), os.path.join("tests", "test_basic.cadl")):
            assert os.path.isfile(os.path.join(app_dir, rel)), f"Missing scaffolded file: {rel}"

        # 2. Zero-arg cadlc_native run & build (reads cadl.toml)
        rc, out, err = run([stage2, "run"], app_dir)
        assert rc == 0, f"cadlc_native run failed:\n{out}\n{err}"
        assert "Hello from CADL, my_app!" in out and "42" in out, f"Unexpected run output:\n{out}"

        rc, out, err = run([stage2, "build"], app_dir)
        assert rc == 0, f"cadlc_native build failed:\n{out}\n{err}"
        built_bin = os.path.join(app_dir, "target", f"my_app{exe_ext}")
        assert os.path.isfile(built_bin), f"Missing target binary: {built_bin}"

        # 3. cadlc_native test (pass case + fail case)
        rc, out, err = run([stage2, "test"], app_dir)
        assert rc == 0, f"cadlc_native test failed:\n{out}\n{err}"
        assert "[PASS]" in out and "1 passed, 0 failed" in out, f"Unexpected test output:\n{out}"

        bad_test = os.path.join(app_dir, "tests", "test_fail_check.cadl")
        with open(bad_test, "w", encoding="utf-8") as f:
            f.write('fn main() -> i32 { assert(1 == 2, "expected failure"); return 0; }\n')
        rc, out, err = run([stage2, "test"], app_dir)
        assert rc != 0 and "[FAIL]" in out and "1 passed, 1 failed" in out, f"Expected failing test:\nrc={rc}\n{out}\n{err}"
        os.remove(bad_test)

        # 4. cadlc_native fmt --check & fmt
        messy_file = os.path.join(app_dir, "src", "utils.cadl")
        with open(messy_file, "w", encoding="utf-8") as f:
            f.write("fn add(a: i32, b: i32) -> i32 {\nreturn a + b;\n}\n\n\nfn greet(who: str) -> str {\n  return str_concat(\"Hello from CADL, \", str_concat(who, \"!\"));\n}\n")
        rc, out, err = run([stage2, "fmt", "--check"], app_dir)
        assert rc != 0 and "[needs fmt]" in out, f"Expected fmt --check failure:\nrc={rc}\n{out}\n{err}"

        rc, out, err = run([stage2, "fmt"], app_dir)
        assert rc == 0 and "[formatted]" in out, f"cadlc_native fmt failed:\n{out}\n{err}"

        rc, out, err = run([stage2, "fmt", "--check"], app_dir)
        assert rc == 0, f"cadlc_native fmt --check should pass after fmt:\n{out}\n{err}"

        # 5. Reusable local package dependency: cadlc_native add mymath --path ../mymath
        lib_dir = os.path.join(tmp, "mymath")
        os.makedirs(os.path.join(lib_dir, "src"), exist_ok=True)
        with open(os.path.join(lib_dir, "src", "lib.cadl"), "w", encoding="utf-8") as f:
            f.write("fn square(x: i32) -> i32 {\n    return x * x;\n}\n")

        rc, out, err = run([stage2, "add", "mymath", "--path", "../mymath"], app_dir)
        assert rc == 0, f"cadlc_native add failed:\n{out}\n{err}"

        with open(os.path.join(app_dir, "src", "main.cadl"), "w", encoding="utf-8") as f:
            f.write(
                'import "utils.cadl";\n'
                'import "mymath";\n'
                'fn main() -> i32 {\n'
                '    println(to_str(square(7) + add(1, 2)));\n'
                '    return 0;\n'
                '}\n'
            )

        rc, out, err = run([stage2, "run"], app_dir)
        assert rc == 0, f"Cross-package cadlc_native run failed:\n{out}\n{err}"
        assert "52" in out, f"Expected 52 from square(7)+add(1,2), got:\n{out}"

        print("PASS: CADL v14C Project & Package System (new/init, cadl.toml build/run, test, fmt --check, add --path)")


if __name__ == "__main__":
    main()

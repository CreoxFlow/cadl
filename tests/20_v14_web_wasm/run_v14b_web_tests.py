#!/usr/bin/env python3
"""CADL v14B Web/WASM Export (cadlc build --web & cadlc_native build --web) Verification Suite."""
import os
import shutil
import stat
import subprocess
import sys
import tempfile


def run(cmd, cwd, env=None):
    res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    return res.returncode, res.stdout, res.stderr


def create_shim_emcc(shim_dir: str, log_file: str) -> str:
    py_script = os.path.join(shim_dir, "_emcc_shim.py")
    with open(py_script, "w", encoding="utf-8") as f:
        f.write(
            f'import os, sys\n'
            f'with open({log_file!r}, "w", encoding="utf-8") as lf: lf.write(" ".join(sys.argv[1:]))\n'
            f'out_html = "index.html"\n'
            f'for i, a in enumerate(sys.argv):\n'
            f'    if a == "-o" and i + 1 < len(sys.argv): out_html = sys.argv[i + 1]\n'
            f'with open(out_html, "w", encoding="utf-8") as hf: hf.write("<html>ok</html>")\n'
            f'with open(os.path.splitext(out_html)[0] + ".wasm", "wb") as wf: wf.write(b"\\x00asm\\x01\\x00\\x00\\x00")\n'
        )
    if os.name == "nt":
        shim = os.path.join(shim_dir, "emcc.bat")
        with open(shim, "w", encoding="utf-8") as f:
            f.write(f'@echo off\n"{sys.executable}" "{py_script}" %*\n')
        return shim
    shim = os.path.join(shim_dir, "emcc")
    with open(shim, "w", encoding="utf-8") as f:
        f.write(f'#!/bin/sh\nexec "{sys.executable}" "{py_script}" "$@"\n')
    os.chmod(shim, os.stat(shim).st_mode | stat.S_IEXEC)
    return shim


def main():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    cadlc_py = sys.argv[1] if len(sys.argv) > 1 else os.path.join(repo_root, "bin", "cadlc.py")
    exe_ext = ".exe" if os.name == "nt" else ""
    compiler_entry = os.path.join(repo_root, "compiler_cadl", "main.cadl")
    parity_test = os.path.join(repo_root, "tests", "19_v14_selfhost_parity", "test_v14a_parity.cadl")

    with tempfile.TemporaryDirectory(prefix="cadl_v14b_web_") as tmp:
        # Create a clean cross-stage CADL sample for Stage-0 --web
        sample_cadl = os.path.join(tmp, "web_demo.cadl")
        with open(sample_cadl, "w", encoding="utf-8") as f:
            f.write(
                'fn add(a: i64, b: i64) -> i64 { return a + b; }\n'
                'fn main() -> i32 {\n'
                '    let total: i64 = add(20, 22);\n'
                '    println("CADL Web/WASM demo: {}", total);\n'
                '    return 0;\n'
                '}\n'
            )

        # 1. Stage-0 --web bundle generation (with shim emcc on PATH)
        shim_dir = os.path.join(tmp, "shim_bin")
        os.makedirs(shim_dir, exist_ok=True)
        log_stage0 = os.path.join(tmp, "emcc_stage0.log")
        create_shim_emcc(shim_dir, log_stage0)

        env_shim = dict(os.environ)
        env_shim["PATH"] = shim_dir + os.pathsep + env_shim.get("PATH", "")

        out0 = os.path.join(tmp, "web_stage0")
        rc, out, err = run([sys.executable, cadlc_py, "build", sample_cadl, "--web", "-o", out0], repo_root, env=env_shim)
        assert rc == 0, f"Stage-0 --web failed:\n{out}\n{err}"
        web_c0 = os.path.join(out0, "web_demo_web.c")
        assert os.path.isfile(web_c0), "Missing Stage-0 _web.c"
        assert os.path.isfile(os.path.join(out0, "cadl_web_shell.html")), "Missing Stage-0 shell HTML"
        assert os.path.isfile(os.path.join(out0, "index.html")), "Missing Stage-0 index.html"
        assert os.path.isfile(os.path.join(out0, "build_web.ps1")), "Missing Stage-0 build_web.ps1"
        assert os.path.isfile(os.path.join(out0, "build_web.sh")), "Missing Stage-0 build_web.sh"
        with open(os.path.join(out0, "cadl_web_shell.html"), encoding="utf-8") as sf:
            shell_txt = sf.read()
        assert "{{{ SCRIPT }}}" in shell_txt and 'id="canvas"' in shell_txt and 'id="output"' in shell_txt
        with open(log_stage0, encoding="utf-8") as lf:
            s0_args = lf.read()
        assert "-std=c99" in s0_args and "-sALLOW_MEMORY_GROWTH=1" in s0_args and "--shell-file" in s0_args, f"Unexpected emcc args: {s0_args}"

        # 2. Stage-2 native cadlc --web export + real GCC __EMSCRIPTEN__ syntax check
        stage1 = os.path.join(tmp, f"cadlc_stage1{exe_ext}")
        rc, out, err = run([sys.executable, cadlc_py, "build", compiler_entry, "-o", stage1, "--no-cache"], repo_root)
        assert rc == 0, f"Stage-1 build failed:\n{out}\n{err}"

        log_stage2 = os.path.join(tmp, "emcc_stage2.log")
        create_shim_emcc(shim_dir, log_stage2)
        out2 = os.path.join(tmp, "web_stage2")
        rc, out, err = run([stage1, "build", parity_test, "--web", "-o", out2], repo_root, env=env_shim)
        assert rc == 0, f"Native --web failed:\n{out}\n{err}"
        web_c2 = os.path.join(out2, "test_v14a_parity_web.c")
        assert os.path.isfile(web_c2) and os.path.isfile(os.path.join(out2, "cadl_web_shell.html"))
        assert os.path.isfile(os.path.join(out2, "index.html")), "Missing Native index.html"
        with open(log_stage2, encoding="utf-8") as lf:
            s2_args = lf.read()
        assert "-std=c99" in s2_args and "-sALLOW_MEMORY_GROWTH=1" in s2_args and "--shell-file" in s2_args

        # 3. Verify emitted C99 from both Stage-0 and Native compiles cleanly with GCC under -D__EMSCRIPTEN__
        cc = shutil.which("gcc") or shutil.which("clang")
        assert cc, "gcc/clang required for C99 syntax check"
        rc, out, err = run([cc, "-fsyntax-only", "-std=c99", "-D__EMSCRIPTEN__", web_c0], repo_root)
        assert rc == 0, f"Stage-0 GCC -D__EMSCRIPTEN__ syntax check failed:\n{out}\n{err}"
        rc, out, err = run([cc, "-fsyntax-only", "-std=c99", "-D__EMSCRIPTEN__", web_c2], repo_root)
        assert rc == 0, f"Native GCC -D__EMSCRIPTEN__ syntax check failed:\n{out}\n{err}"

        print("PASS: CADL v14B Web/WASM export (Stage-0 + native --web, Emscripten flags, __EMSCRIPTEN__ C99 check)")


if __name__ == "__main__":
    main()

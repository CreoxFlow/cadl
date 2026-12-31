#!/usr/bin/env python3
"""CADL v12 Phase 2B — Live Shader Hot-Reload & Struct-Safe Schema Migration Test Suite."""
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CADLC = os.path.abspath(sys.argv[1]) if (len(sys.argv) > 1 and not sys.argv[1].startswith("-")) else shutil.which("cadlc")
if not CADLC:
    print("Usage: python run_v12_2b_tests.py <path/to/cadlc.py> [--debug|--sanitize]")
    sys.exit(1)

USE_SANITIZE = "--sanitize" in sys.argv
USE_DEBUG = "--debug" in sys.argv


def cadlc_cmd(*args):
    if CADLC.endswith(".py"):
        return [sys.executable, CADLC] + list(args)
    return [CADLC] + list(args)


def run(cmd, **kw):
    res = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, **kw)
    if res.returncode != 0:
        print("FAILED:", " ".join(cmd))
        print(res.stdout)
        print(res.stderr, file=sys.stderr)
        sys.exit(res.returncode)
    return res


print("==================================================================")
print("=== CADL v12 Phase 2B — Shader & Struct-Safe Hot-Reload Suite ===")

# 1. Headless GLSL 330+ live shader hot-reload + safe error fallback test
sh_flags = ["run", "test_shader_hotreload.cadl", "--no-cache"]
if USE_SANITIZE:
    sh_flags += ["--debug", "--sanitize"]
elif USE_DEBUG:
    sh_flags += ["--debug"]
r_sh = run(cadlc_cmd(*sh_flags))
assert "SHADER_HOTRELOAD_TEST_PASSED" in r_sh.stdout, r_sh.stdout
print("[1/4] Shader hot-reload + safe fallback:", [l for l in r_sh.stdout.splitlines() if "PASSED" in l][-1])

# Clean temp shader files
for tmpf in ("_tmp_hot_pbr.vert", "_tmp_hot_pbr.frag"):
    p = os.path.join(HERE, tmpf)
    if os.path.exists(p):
        os.remove(p)

# 2. Live DLL/SO v1 -> v2 -> v3 struct-safe schema migration test
lib_name = "hot_struct.dll" if os.name == "nt" else "libhot_struct.so"
lib_path = os.path.join(HERE, lib_name)
host_bin = os.path.join(HERE, "struct_host.exe" if os.name == "nt" else "struct_host")
m1 = os.path.join(HERE, ".hot_ready_v1")
m2 = os.path.join(HERE, ".hot_ready_v2")
for p in (lib_path, host_bin, m1, m2):
    if os.path.exists(p):
        os.remove(p)

run(cadlc_cmd("build", "hot_struct_v1.cadl", "--shared", "--debug", "-o", lib_path))
host_flags = ["build", "test_struct_migration_host.cadl", "-o", host_bin, "--no-cache"]
if USE_SANITIZE:
    host_flags += ["--debug", "--sanitize"]
elif USE_DEBUG:
    host_flags += ["--debug"]
run(cadlc_cmd(*host_flags))

proc = subprocess.Popen([host_bin], cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def wait_marker(path, timeout=10.0):
    dl = time.time() + timeout
    while not os.path.isfile(path) and time.time() < dl:
        if proc.poll() is not None:
            break
        time.sleep(0.02)
    if not os.path.isfile(path):
        out, err = proc.communicate(timeout=5)
        print(f"Host exited early before {os.path.basename(path)}!\n{out}\n{err}", file=sys.stderr)
        sys.exit(1)


wait_marker(m1)
time.sleep(0.05)
t_v2 = time.perf_counter()
tmp_v2 = lib_path + ".v2.tmp"
run(cadlc_cmd("build", "hot_struct_v2.cadl", "--shared", "--debug", "-o", tmp_v2))
st = os.stat(tmp_v2)
os.utime(tmp_v2, (st.st_atime, st.st_mtime + 2))
os.replace(tmp_v2, lib_path)
dt_v2 = (time.perf_counter() - t_v2) * 1000.0

wait_marker(m2)
time.sleep(0.05)
t_v3 = time.perf_counter()
tmp_v3 = lib_path + ".v3.tmp"
run(cadlc_cmd("build", "hot_struct_v3.cadl", "--shared", "--debug", "-o", tmp_v3))
st = os.stat(tmp_v3)
os.utime(tmp_v3, (st.st_atime, st.st_mtime + 4))
os.replace(tmp_v3, lib_path)
dt_v3 = (time.perf_counter() - t_v3) * 1000.0

out, err = proc.communicate(timeout=15)
if proc.returncode != 0:
    print("Struct migration host failed!\n", out, err, file=sys.stderr)
    sys.exit(proc.returncode)
assert "STRUCT_MIGRATION_HOTRELOAD_PASSED" in out, out
print(f"[2/4] Live struct schema v1->v2->v3:   {out.strip()} (v2={dt_v2:.0f}ms, v3={dt_v3:.0f}ms)")

# 3. Verify `cadlc watch --hot --once` in-process build + shader watching
watch_lib = os.path.join(HERE, "watch_once_test.dll" if os.name == "nt" else "libwatch_once_test.so")
if os.path.exists(watch_lib):
    os.remove(watch_lib)
r_w = run(cadlc_cmd("watch", "--hot", "--once", "hot_struct_v1.cadl", "-o", watch_lib))
assert "Hot-built" in r_w.stdout and "Shader ready:" in r_w.stdout, r_w.stdout
assert os.path.isfile(watch_lib), "watch --hot --once did not emit shared library"
print("[3/4] cadlc watch --hot --once:        " + [l for l in r_w.stdout.splitlines() if "Hot-built" in l][-1])

# 4. Verify interactive GPU live-shader demo compiles cleanly
demo_bin = os.path.join(HERE, "demo_hot_shader_scene.exe" if os.name == "nt" else "demo_hot_shader_scene")
run(cadlc_cmd("build", "demo_hot_shader_scene.cadl", "-o", demo_bin, "--no-cache"))
assert os.path.isfile(demo_bin), "demo_hot_shader_scene failed to build"
print("[4/4] demo_hot_shader_scene.cadl:      compiled cleanly")

# Cleanup temp artifacts
for p in (lib_path, host_bin, m1, m2, watch_lib, demo_bin):
    if os.path.exists(p):
        os.remove(p)

print("PHASE2B_ALL_TESTS_PASSED")

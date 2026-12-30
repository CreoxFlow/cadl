import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CADLC = os.path.abspath(sys.argv[1]) if (len(sys.argv) > 1 and not sys.argv[1].startswith("-")) else shutil.which("cadlc")
if not CADLC:
    print("Usage: python run_v103_tests.py <path/to/cadlc.py>")
    sys.exit(1)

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

print("==============================================================")
print("=== CADL 10.3.0 Incremental .o Cache & Hot-Reload Test Suite ===")

# --- Part 1: Per-Module .o Incremental Caching ---
shutil.rmtree(os.path.join(HERE, "target"), ignore_errors=True)
inc_file = os.path.join(HERE, "test_incremental_v103.cadl")
with open(inc_file, "r", encoding="utf-8") as f:
    orig_inc = f.read()

try:
    t0 = time.perf_counter()
    r1 = run(cadlc_cmd("run", "test_incremental_v103.cadl"))
    t1 = (time.perf_counter() - t0) * 1000.0
    print(f"[1/4] Cold build (PCH + 3 .o): {r1.stdout.splitlines()[0]}")

    # Modify ONLY the entry file (mod_math.cadl & mod_physics.cadl untouched!)
    with open(inc_file, "w", encoding="utf-8") as f:
        f.write(orig_inc.replace("rev 1", "rev 2"))

    r2 = run(cadlc_cmd("run", "test_incremental_v103.cadl"))
    line2 = r2.stdout.splitlines()[0]
    print(f"[2/4] Incremental 1-file edit: {line2}")
    assert "obj 2/3 reused" in line2, f"Expected 'obj 2/3 reused' in: {line2}"
    assert "rev 2" in r2.stdout, "Expected rev 2 output"

    r3 = run(cadlc_cmd("run", "test_incremental_v103.cadl"))
    line3 = r3.stdout.splitlines()[0]
    print(f"[3/4] Unchanged rebuild:       {line3}")
    assert "cache hit" in line3, f"Expected cache hit in: {line3}"
finally:
    with open(inc_file, "w", encoding="utf-8") as f:
        f.write(orig_inc)

# --- Part 2: Live State-Preserving DLL/SO Hot-Reload ---
lib_name = "hot_logic.dll" if os.name == "nt" else "libhot_logic.so"
lib_path = os.path.join(HERE, lib_name)
ready_marker = os.path.join(HERE, ".hot_ready_v1")
for p in (lib_path, ready_marker):
    if os.path.exists(p):
        os.remove(p)

# Build v1 shared library
r_v1 = run(cadlc_cmd("build", "hot_logic_v1.cadl", "--shared", "-o", lib_path))
print(f"[4/4] Built v1 shared lib:     {r_v1.stdout.splitlines()[0]}")

# Build host binary (also verify --debug + --sanitize on POSIX)
host_bin = os.path.join(HERE, "hot_host.exe" if os.name == "nt" else "hot_host")
build_flags = ["build", "test_hot_reload_v103.cadl", "-o", host_bin]
if "--sanitize" in sys.argv:
    build_flags += ["--debug", "--sanitize"]
elif "--debug" in sys.argv:
    build_flags += ["--debug"]
run(cadlc_cmd(*build_flags))

# Launch live host process
proc = subprocess.Popen([host_bin], cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

# Wait for host to finish v1 ticks
deadline = time.time() + 10.0
while not os.path.isfile(ready_marker) and time.time() < deadline:
    if proc.poll() is not None:
        break
    time.sleep(0.02)

if not os.path.isfile(ready_marker):
    out, err = proc.communicate(timeout=5)
    print("Host exited early before ready marker!\n", out, err, file=sys.stderr)
    sys.exit(1)

# Wait 1.05s on POSIX if needed? Actually hot_reload checks (mtime, size), and v2 has different code/size + we ensure mtime advances!
time.sleep(0.05)
t_swap0 = time.perf_counter()
run(cadlc_cmd("build", "hot_logic_v2.cadl", "--shared", "-o", lib_path))
# Ensure mtime strictly advances even on 1-second mtime filesystems
st = os.stat(lib_path)
os.utime(lib_path, (st.st_atime, st.st_mtime + 2))
t_swap_ms = (time.perf_counter() - t_swap0) * 1000.0

out, err = proc.communicate(timeout=15)
if proc.returncode != 0:
    print("Hot-reload host failed!\n", out, err, file=sys.stderr)
    sys.exit(proc.returncode)

print(out.strip())
print(f"Live v1 -> v2 shared lib hot-swap rebuild took {t_swap_ms:.1f} ms")

# --- Part 3: Verify 3D Hot-Reload Demo compiles cleanly ---
demo_lib = os.path.join(HERE, "demo_3d_hot_logic.dll" if os.name == "nt" else "libdemo_3d_hot_logic.so")
demo_bin = os.path.join(HERE, "demo_3d_hot_host.exe" if os.name == "nt" else "demo_3d_hot_host")
run(cadlc_cmd("build", "demo_3d_hot_logic.cadl", "--shared", "-o", demo_lib))
run(cadlc_cmd("build", "demo_3d_hot_host.cadl", "-o", demo_bin))
print("  [PASS] 3D hot-reload demo (host + shared logic) compiled cleanly")

# Cleanup temp test binaries/markers
for p in (ready_marker, host_bin, demo_bin):
    if os.path.exists(p):
        os.remove(p)

print("==============================================================")
print("ALL CADL 10.3.0 INCREMENTAL .O & HOT-RELOAD TESTS PASSED!")

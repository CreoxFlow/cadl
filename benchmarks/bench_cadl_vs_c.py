#!/usr/bin/env python3
"""CADL v10.0.0 vs C/GCC (-O3 -march=native) Compile & Runtime Benchmark Suite."""
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_args = [a for a in sys.argv[1:] if a != "--cadlc"]
CADLC = os.path.abspath(_args[0]) if _args else shutil.which("cadlc")
if not CADLC:
    print("Usage: python bench_cadl_vs_c.py <path/to/cadlc.py_or_cadlc.exe>")
    sys.exit(1)

CC = shutil.which("gcc") or shutil.which("clang")
if not CC:
    print("Error: gcc or clang required.", file=sys.stderr)
    sys.exit(1)

RUNS = 5
WORKLOADS = [
    ("bench_nbody", "3D N-Body Gravity (500 bodies x 120 steps, SoA)"),
    ("bench_primes", "Prime Counter (trial division to 300k)"),
    ("bench_matmul", "Dense 256x256 Matrix Multiply (f32)"),
    ("bench_particles", "Particle Physics (100k particles x 150 frames, SoA)"),
]

def cadlc_cmd(*args):
    if CADLC.endswith(".py"):
        return [sys.executable, CADLC] + list(args)
    return [CADLC] + list(args)

def time_run(bin_path: str):
    times = []
    out_txt = ""
    for _ in range(RUNS):
        t0 = time.perf_counter()
        r = subprocess.run([bin_path], capture_output=True, text=True)
        dt = (time.perf_counter() - t0) * 1000.0
        if r.returncode != 0:
            raise RuntimeError(f"{bin_path} failed: {r.stderr}")
        out_txt = r.stdout.strip()
        times.append(dt)
    return statistics.median(times), out_txt

ext = ".exe" if os.name == "nt" else ""
rows = []

print("==========================================================================")
print(f"CADL v10.0.0 vs C/GCC (-O3 -march=native) Benchmark Suite ({RUNS} runs median)")
print("==========================================================================")

with tempfile.TemporaryDirectory(prefix="cadl_bench_") as tmp:
    # Warm up CADL PCH once so incremental rebuild timing reflects normal dev workflow
    shutil.rmtree(os.path.join(HERE, "target"), ignore_errors=True)
    warm_bin = os.path.join(tmp, f"warm{ext}")
    subprocess.run(cadlc_cmd("build", os.path.join(HERE, "bench_primes.cadl"), "-o", warm_bin), capture_output=True)

    for name, desc in WORKLOADS:
        cadl_src = os.path.join(HERE, f"{name}.cadl")
        c_src = os.path.join(HERE, f"{name}.c")
        cadl_bin = os.path.join(tmp, f"{name}_cadl{ext}")
        c_bin = os.path.join(tmp, f"{name}_c{ext}")

        # Compile CADL (warm PCH, fresh .o)
        t0 = time.perf_counter()
        r_cadl = subprocess.run(cadlc_cmd("build", cadl_src, "-o", cadl_bin), capture_output=True, text=True)
        cadl_build_ms = (time.perf_counter() - t0) * 1000.0
        if r_cadl.returncode != 0:
            print(f"[FAIL] {name}.cadl:\n{r_cadl.stdout}\n{r_cadl.stderr}", file=sys.stderr)
            sys.exit(1)

        # Compile C99 (-O3 -march=native)
        t0 = time.perf_counter()
        r_c = subprocess.run([CC, "-O3", "-march=native", "-std=c99", c_src, "-o", c_bin, "-lm"], capture_output=True, text=True)
        c_build_ms = (time.perf_counter() - t0) * 1000.0
        if r_c.returncode != 0:
            print(f"[FAIL] {name}.c:\n{r_c.stderr}", file=sys.stderr)
            sys.exit(1)

        cadl_run_ms, cadl_out = time_run(cadl_bin)
        c_run_ms, c_out = time_run(c_bin)

        if cadl_out != c_out:
            print(f"[MISMATCH] {name}: CADL='{cadl_out}' vs C='{c_out}'", file=sys.stderr)
            sys.exit(1)

        ratio = cadl_run_ms / c_run_ms if c_run_ms > 0 else 1.0
        cadl_kb = os.path.getsize(cadl_bin) / 1024.0
        rows.append((name, desc, cadl_build_ms, c_build_ms, cadl_run_ms, c_run_ms, ratio, cadl_kb, cadl_out))
        print(f"  [PASS] {name:16s} | CADL {cadl_run_ms:6.2f} ms vs C {c_run_ms:6.2f} ms ({ratio:.2f}x) | build {cadl_build_ms:5.1f} ms | {cadl_out}")

md_lines = [
    "# CADL v10.0.0 vs C/GCC (`-O3 -march=native`) Benchmarks",
    "",
    "| Workload | CADL Runtime | C/GCC Runtime | Ratio (CADL/C) | CADL Build | C/GCC Build | Binary Size | Checksum |",
    "|---|---:|---:|---:|---:|---:|---:|---|",
]
for name, desc, cb, gb, cr, gr, ratio, kb, out in rows:
    md_lines.append(
        f"| **{name}** ({desc}) | {cr:.2f} ms | {gr:.2f} ms | **{ratio:.2f}x** | {cb:.1f} ms | {gb:.1f} ms | {kb:.1f} KB | `{out}` |"
    )

res_path = os.path.join(HERE, "RESULTS.md")
with open(res_path, "w", encoding="utf-8") as f:
    f.write("\n".join(md_lines) + "\n")

print("--------------------------------------------------------------------------")
print(f"All {len(rows)} benchmarks matched C/GCC checksums 100%! Saved -> {res_path}")

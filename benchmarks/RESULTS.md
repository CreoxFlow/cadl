# CADL v10.0.0 vs C/GCC (`-O3 -march=native`) Benchmarks

All workloads are matched algorithm-for-algorithm in CADL and C99, compiled with `-O3 -march=native`, measured over 5 runs (median), and verified for **100% checksum parity**.

Run locally:
```bash
python3 benchmarks/bench_cadl_vs_c.py bin/cadlc.py
```

## Windows 10 x64 — MinGW-w64 GCC 16.2.0 (`-O3 -march=native`)

| Workload | CADL Runtime | C/GCC Runtime | Ratio (CADL/C) | CADL Build | Checksum |
|---|---:|---:|---:|---:|---|
| **bench_primes** (Prime Counter to 300k) | 13.32 ms | 13.37 ms | **1.00x** | 249.0 ms | `primes=25997` |
| **bench_particles** (100k particles × 150 frames, SoA) | 16.30 ms | 12.51 ms | **1.30x** | 522.7 ms | `particles=6923938.5` |
| **bench_matmul** (Dense 256×256 `f32` Matrix Multiply) | 13.13 ms | 5.06 ms | **2.59x** | 634.2 ms | `matmul=4110735.0` |
| **bench_nbody** (3D N-Body Gravity, 500 × 120, SoA) | 39.28 ms | 14.23 ms | **2.76x** | 759.2 ms | `nbody=3552.50` |

## Linux x86_64 — GCC 12.2.0 (`-O3 -march=native`)

| Workload | CADL Runtime | C/GCC Runtime | Ratio (CADL/C) | CADL Build | C/GCC Build | Binary Size | Checksum |
|---|---:|---:|---:|---:|---:|---:|---|
| **bench_nbody** (3D N-Body Gravity, 500 × 120, SoA) | 73.46 ms | 71.96 ms | **1.02x** | 306.6 ms | 79.1 ms | 17.4 KB | `nbody=3552.50` |
| **bench_primes** (Prime Counter to 300k) | 11.56 ms | 11.31 ms | **1.02x** | 196.0 ms | 47.6 ms | 17.6 KB | `primes=25997` |
| **bench_particles** (100k particles × 150 frames, SoA) | 5.37 ms | 3.56 ms | **1.51x** | 306.8 ms | 53.2 ms | 17.4 KB | `particles=6923938.5` |
| **bench_matmul** (Dense 256×256 `f32` Matrix Multiply) | 12.17 ms | 1.91 ms | **6.36x** | 303.7 ms | 63.4 ms | 17.4 KB | `matmul=4110735.0` |

*Note: CADL's `vec<T>` indexing is bounds-checked at runtime, which adds modest overhead in tight inner loops like MatMul compared to unchecked raw C pointers.*

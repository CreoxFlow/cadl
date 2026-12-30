<p align="center">
  <img src="assets/cadl_logo_dark.png" alt="CADL Logo" width="420" />
</p>

<h1 align="center">CADL v10.0.0</h1>

<p align="center">
  <strong>A fast, memory-safe, statically typed systems & 3D game-dev language compiling natively to C99.</strong><br/>
  Zero-friction compile-time ownership · Automatic C99 header interop · Sub-60ms incremental hot-reload · Skinned glTF/3D/UI engine · Standalone zero-Python CLI
</p>

<p align="center">
  <a href="https://github.com/CreoxFlow/cadl/releases"><img src="https://img.shields.io/badge/release-v10.0.0-00d2ff?style=flat-square" alt="Release v10.0.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/backend-Native%20C99%20(GCC%2FClang)-f97316?style=flat-square" alt="C99 Backend" />
  <img src="https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20macOS%20%7C%20WASM-6366f1?style=flat-square" alt="Platforms" />
</p>

## Highlights in v10.0.0

- **Zero-Friction Compile-Time Ownership**: Catches use-after-move, use-after-free, double-free, double-join on tasks, and send-after-close on channels at compile time — with automatic RAII ownership transfer and zero lifetime annotations.
- **Automatic C99 Header Interop (`import c`)**: Directly import local or system C headers (`import c "c_math.h" as cm;`, `import c <math.h>;`) with recursive `#include` parsing, companion `.c` auto-linking, `with` / `link` modifiers, and C-dependency cache hashing.
- **Sub-60ms Incremental Builds & Live Hot-Reload**: Per-module `.o` object caching + cached GCC Precompiled Header (`cadl_rt_<hash>.h.gch`), `cadlc build --shared`, cross-platform `hot_*` / `hot_state_*` runtime, and `cadlc watch --hot`.
- **Built-In 3D Engine (Skinned glTF, Raycast Picking & Immediate-Mode UI)**: Software-rendered PBR 3D viewport with skinned skeletal `.gltf`/`.glb` animation (`JOINTS_0`/`WEIGHTS_0` + hierarchical `inverseBindMatrices`), 3D raycast picking (`ray_from_screen`, sphere, AABB, terrain), and immediate-mode UI (`ui_panel`, `ui_button`, `ui_slider`, `ui_checkbox`).
- **Standalone Native `cadlc` Binary & Polished Installers**: Zero Python dependency for end users via GitHub Release binaries (`cadlc-windows-x64.exe`, `cadlc-linux-x64`, `cadlc-macos-arm64`). Windows `install.ps1` auto-converts `cadl_icon.png` to `cadl.ico`, registers the `CADL.File` ProgID (`"CADL Source File"` + opens in VS Code), and refreshes Explorer cleanly via `SHChangeNotify`.

## One-Line Install

### Windows (PowerShell)
```powershell
irm https://raw.githubusercontent.com/CreoxFlow/cadl/main/install.ps1 | iex
```

### Linux / macOS
```bash
curl -fsSL https://raw.githubusercontent.com/CreoxFlow/cadl/main/install.sh | bash
```

Verify your toolchain:
```bash
cadlc --version
cadlc doctor
```

## Quick Example

```cadl
import c "c_math.h" as cm;

fn main() {
    let a: cm.CVec2 = cm.CVec2 { x: 1.0, y: 2.0 };
    let b: cm.CVec2 = cm.CVec2 { x: 2.0, y: 2.0 };
    let len: f32 = cm.cvec2_len(cm.cvec2_add(a, b));
    println(f"CADL v10.0.0 ready! |(3, 4)| = {len:.2f}");
}
```

Run natively with zero configuration:
```bash
cadlc run main.cadl
```

## Benchmarks: CADL v10.0.0 vs C/GCC (`-O3 -march=native`)

All workloads are matched algorithm-for-algorithm in CADL and C99 (5-run median, **100% checksum parity**). Full details in [`benchmarks/RESULTS.md`](benchmarks/RESULTS.md).

### Windows 10 x64 — MinGW-w64 GCC 16.2.0
| Workload | CADL Run | C/GCC Run | Ratio | CADL Build | Checksum |
|---|---:|---:|---:|---:|---|
| **Primes** (to 300k) | 13.32 ms | 13.37 ms | **1.00x** | 249.0 ms | `primes=25997` |
| **Particles** (100k × 150, SoA) | 16.30 ms | 12.51 ms | **1.30x** | 522.7 ms | `particles=6923938.5` |
| **MatMul** (256×256 `f32`) | 13.13 ms | 5.06 ms | **2.59x** | 634.2 ms | `matmul=4110735.0` |
| **N-Body 3D** (500 × 120, SoA) | 39.28 ms | 14.23 ms | **2.76x** | 759.2 ms | `nbody=3552.50` |

### Linux x86_64 — GCC 12.2.0
| Workload | CADL Run | C/GCC Run | Ratio | CADL Build | C Build | Binary Size |
|---|---:|---:|---:|---:|---:|---:|
| **N-Body 3D** (500 × 120, SoA) | 73.46 ms | 71.96 ms | **1.02x** | 306.6 ms | 79.1 ms | 17.4 KB |
| **Primes** (to 300k) | 11.56 ms | 11.31 ms | **1.02x** | 196.0 ms | 47.6 ms | 17.6 KB |
| **Particles** (100k × 150, SoA) | 5.37 ms | 3.56 ms | **1.51x** | 306.8 ms | 53.2 ms | 17.4 KB |
| **MatMul** (256×256 `f32`) | 12.17 ms | 1.91 ms | **6.36x** | 303.7 ms | 63.4 ms | 17.4 KB |

## Documentation & Examples

- **Language Tour** (types, ownership, C99 interop, concurrency, modules): [`docs/LANGUAGE_TOUR.md`](docs/LANGUAGE_TOUR.md)
- **3D Engine & UI Guide** (PBR, skinned glTF, raycast picking, immediate-mode UI, hot-reload): [`docs/ENGINE_3D.md`](docs/ENGINE_3D.md)
- **CLI, LSP & Standalone Packaging**: [`docs/CLI_AND_TOOLING.md`](docs/CLI_AND_TOOLING.md)
- **VS Code Extension (`v10.0.0`)**: [`editors/vscode/cadl-language-10.0.0.vsix`](editors/vscode/cadl-language-10.0.0.vsix)
- **Examples**:
  - `examples/01_hello_ergonomics.cadl` — f-strings, labeled loops, structs, slices
  - `examples/02_concurrency_chan_task.cadl` — typed `chan<T>` and `task<T>`
  - `examples/03_modules/` — multi-file modules & visibility
  - `examples/04_3d_capsule_pbr/` — 3D PBR scene & capsule physics
  - `examples/05_3d_gltf_hud/` — glTF/GLB loading & 2D HUD
  - `examples/06_c_interop/` — zero-boilerplate `import c` C99 interop
  - `examples/07_hot_reload_3d/` — live 3D game-logic hot-reload (`cadlc watch --hot`)
  - `examples/08_skinned_gltf_raycast_ui/` — skinned skeletal glTF + 3D raycast picking + UI widgets

## Running the Full Test Suite

```bash
python3 tests/run_all.py --cadlc bin/cadlc.py --release --debug
```

## License

MIT License — see [`LICENSE`](LICENSE).

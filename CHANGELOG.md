# Changelog

All notable changes to **CADL** are documented in this file.

## [10.0.0] - 2026-12-31

### Added
- **Compile-Time Ownership & Move Safety (Phase 1)**:
  - Zero-friction static `OwnershipChecker` catching use-after-move (`vec`, `map`, `struct`, struct field moves), use-after-free, double-free, `defer` double-free, double-join on `task<T>`, send-after-close on `chan<T>`, and conditional/loop move hazards at compile time with zero lifetime annotations.
  - Automatic RAII ownership transfer across function returns and scopes.
  - 12 negative compile-error tests + full positive ownership suite (`tests/08_v10_ownership/`).
- **Automatic C99 Header Interop (Phase 2)**:
  - Native `import c "header.h" [as alias] [with "extra.c"] [link "lib"];` and `import c <math.h>;` syntax.
  - Recursive `#include` discovery, typedef/struct/enum/function prototype extraction, companion `.c` auto-linking, and C-dependency build-cache hashing.
  - Full test suite + negative tests (`tests/09_v10_c_interop/`) and example (`examples/06_c_interop/`).
- **Per-Module Incremental `.o` Caching & Live Hot-Reload (Phase 3)**:
  - Per-module `.o` object compilation + cached GCC Precompiled Header (`cadl_rt_<hash>.h.gch`) enabling ~55 ms incremental rebuilds.
  - `cadlc build --shared` for native `.dll`/`.so`/`.dylib` output.
  - Cross-platform Win32/POSIX `hot_*` & `hot_state_*` runtime APIs plus `cadlc watch --hot [--host host.cadl]`.
  - Automated incremental & hot-reload test suite (`tests/10_v10_incremental_hotreload/`) and live 3D hot-reload example (`examples/07_hot_reload_3d/`).
- **Skinned Skeletal glTF/GLB, 3D Raycast Picking & Immediate-Mode UI (Phase 4)**:
  - Full CPU linear-blend skinning for `.gltf`/`.glb` models (`JOINTS_0`, `WEIGHTS_0`, `skins`, `MAT4` `inverseBindMatrices`, hierarchical joint transforms).
  - 3D raycast picking API: `ray_from_screen`, `ray_set`, `ray_hit_sphere`, `ray_hit_aabb`, `ray_hit_terrain`.
  - Immediate-mode UI widgets: `ui_begin`, `ui_end`, `ui_panel`, `ui_label`, `ui_button`, `ui_slider`, `ui_checkbox`, `ui_wants_mouse`.
  - Automated engine test suite (`tests/11_v10_skinned_raycast_ui/`) and live 3D interactive demo (`examples/08_skinned_gltf_raycast_ui/`).
- **Standalone Native `cadlc` Binary, Benchmarks & Polished Installers (Phase 5)**:
  - Frozen standalone binary support in `cadlc.py` (`_cadlc_self_cmd()` + `cadlc doctor` native runtime reporting).
  - Cross-platform `scripts/build_standalone.py` (PyInstaller/Nuitka single-file builder with pure-Python `cadl_icon.png` -> `cadl.ico` embedding, SHA-256 checksums, and post-build smoke test).
  - Automated GitHub Actions release matrix (`.github/workflows/release.yml`) publishing Windows, Linux, and macOS binaries + `SHA256SUMS.txt`.
  - CADL vs C/GCC (`-O3 -march=native`) benchmark suite (`benchmarks/`) with 100% checksum parity across Windows GCC 16.2 and Linux GCC 12.2.
  - Updated `install.ps1` (standalone `cadlc-windows-x64.exe` first + `cadlc.py` fallback, pure-PowerShell `cadl.ico` conversion, `CADL.File` ProgID with CADL logo + VS Code open command, zero-flicker `SHChangeNotify` refresh, `.vsix` auto-install) and `install.sh`.
- **VS Code Extension v10.0.0 (`editors/vscode/cadl-language-10.0.0.vsix`)**:
  - Updated LSP launcher to auto-detect standalone native `cadlc.exe`/`cadlc` before falling back to `cadlc.py`.
  - Updated TextMate grammar with v10 keywords (`with`, `link`, `move`).

## [9.0.0] - 2026-12-30

### Added
- Full language & 3D engine baseline: typed `chan<T>` / `task<T>` concurrency, f-strings with format specifiers, labeled loops, multi-file modules with `pub` visibility, 3D PBR renderer with capsule physics, static/node-animated glTF/GLB loader, 2D HUD, built-in LSP server (`cadlc lsp`), VS Code extension v9.0.0, and unified CI regression runner.

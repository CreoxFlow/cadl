# CADL v14.5.0 — Zero-Dependency Standalone Update (Bundled TinyCC Fallback)

A focused maintenance & ergonomics update that lets **CADL** install and compile native `.exe` programs on a brand-new Windows machine with **zero Python, zero GCC/MinGW, and zero `winget`**.

## What's New
- **Automatic Bundled TinyCC (`tcc`) Fallback in `cadlc_native`**:
  - When `gcc`, `clang`, and `cc` are not on `PATH`, `cadlc_native` automatically locates `<exe_dir>/tcc/tcc.exe` (or `tools/tcc/tcc.exe`, or `tcc` on `PATH`) and compiles with TinyCC-compatible flags (`-I<tcc_dir>/include`, `-I<tcc_dir>/include/winapi`, `-L<tcc_dir>/lib`, omitting GCC-only flags).
  - Supports `CADL_CC=tcc` (or any C compiler path) to override compiler selection explicitly.
  - When GCC or Clang *is* installed, `cadlc_native` still prefers it automatically for full `-O2` optimizations and 3D OpenGL builds.
- **Zero-Dependency `cadl-setup.exe`**:
  - `tools/build_windows_installer.py` now supports `--tcc-dir` (auto-detecting `tools/tcc/`), recursively embeds TinyCC inside `cadl-setup.exe`, extracts it to `%USERPROFILE%\cadl\bin\tcc\`, and skips the GCC/`winget` prompt when bundled.
- **PowerShell 5.1 Release Script Fixes**:
  - Added pure-ASCII `tools/release_v14_5.ps1` with automatic `dist/` creation, `--out` flag alignment, and automatic TinyCC bundling.

## Downloads
- **`cadl-setup.exe`** — Double-click 1-step Windows installer (includes `cadlc_native.exe`, `runtime_c99.h`, and bundled TinyCC).
- **`cadlc_native.exe`** — Standalone self-hosted native CADL compiler binary (portable, no installer needed).

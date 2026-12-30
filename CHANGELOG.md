# Changelog

All notable releases of **CADL** are documented in this file.

## [9.0.0] - 2026-12-31 — Public Launch Release
- Assembled complete GitHub repository layout (`bin/`, `examples/`, `tests/`, `docs/`, `editors/vscode/`, `assets/`).
- Added GitHub Actions CI matrix (`.github/workflows/ci.yml`) testing Windows MinGW-w64 and Ubuntu GCC + ASan/UBSan/LSan.
- Packaged `cadl-language-9.0.0.vsix` VS Code extension and updated `install.ps1` / `install.sh` for one-command installation.
- Added full documentation suite (`LANGUAGE_TOUR.md`, `ENGINE_3D.md`, `CLI_AND_TOOLING.md`) and runnable examples.

## [8.9.0 - 8.9.2] - 2026-12-30 — Editor Tooling, LSP Polish & Unified Suite
- Packaged zero-dependency VS Code extension (`.vsix`) with full TextMate grammar, 18 snippets, and JSON-RPC 2.0 LSP client.
- Upgraded `cadlc lsp` with `///` doc-comment hover, rich builtin docs, cross-file `mod.item` & `from mod import` go-to-definition, `mod.`/`chan.`/`Task.` completion, document symbols, and Windows binary stdio mode.
- Consolidated all regression tests into `tests/` with cross-platform `tests/run_all.py`.
- Added Windows headless safety guards for procedural PBR texture generators (`v8.9.1`–`v8.9.2`).

## [8.8.0] - 2026-12-30 — glTF/GLB Model Loader & Anchored HUD
- Added zero-dependency glTF 2.0 (`.gltf`/`.glb`) 3D model loader with multi-node TRS transforms and looping keyframe animation.
- Added 9-point resolution-independent HUD widgets: health/progress bars, crosshair, radar minimap with world-space blips, and anchored scaled text.

## [8.7.0 - 8.7.1] - 2026-12-30 — 3D Capsule Controller, PBR Maps & Post-Processing
- Added 3D capsule character controller with gravity, AABB wall sliding, 0.45m step-up, and terrain collision.
- Upgraded PBR fragment shader with screen-space cotangent TBN normal mapping and roughness maps + procedural generators.
- Added offscreen FBO bloom + vignette post-processing pass and live 3D demo.

## [8.6.0] - 2026-12-30 — Namespaced Modules & Visibility
- Added `pub` visibility enforcement, namespaced imports (`import mod`, `import mod as alias`), selective imports (`from mod import a, b as c`), and diamond import deduplication.

## [8.5.0] - 2026-12-30 — Language Ergonomics
- Added `f"..."` format specifiers (`:.2f`, `:04d`, `:x`, `:X`), `0..=N` inclusive ranges, `for i, v in ...` indexed loops, `[T; N]` fixed-size stack arrays, and labeled `'label:` `break`/`continue` with `defer` cleanup.

## [8.3.0 - 8.4.0] - 2026-12-30 — Typed Concurrency & Stdlib/3D Polish
- Added typed bounded channels `chan<T>` and `spawn` returning typed `Task<T>` handles.
- Polished standard library utilities, `cadlc doctor`, and 3D engine math/rendering primitives.

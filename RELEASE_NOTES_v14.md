# CADL v14.0.0 — Self-Hosted Native Compiler, Web/WASM Export, Project System & Playable 3D Game

## Effortless Windows Setup
Download **`cadl-setup.exe`** below and double-click it — it installs `cadlc_native.exe` + `runtime_c99.h`, adds CADL to your `PATH`, checks for GCC/Clang, creates `Desktop\my_first_cadl\hello.cadl`, compiles & runs it, and opens File Explorer right to your first CADL file.

## Highlights

### v14A — Full Self-Hosting Parity (`compiler_cadl/`)
- Byte-identical Stage-1 → Stage-2 → Stage-3 fixed-point native compiler (`cadlc_native.exe`, zero Python required).
- Native support for `impl` blocks (`self`, `mut self`, static `Type::fn`), monomorphized generics (`struct Pair<A, B>`, `fn f<T>`), `Option<T>` / `Result<T, E>` + pure ISO C99 `?` propagation + exhaustive `match` (`E0315`), C header interop (`import "c:math.h";` + `extern fn`), and content-hashed incremental build caching (~3 ms warm runs).

### v14B — Web & WebAssembly Export (`--web`)
- `cadlc_native build <file.cadl> --web` and `cadlc build <file.cadl> --web --serve` compile CADL to Emscripten WebAssembly (`index.html`, `index.js`, `index.wasm`) with a dark-mode HTML5/WebGL2 browser shell ready for GitHub Pages or itch.io.

### v14C — Native Project & Package System (`cadl.toml`)
- `cadlc_native new <name>` / `init [name]` — scaffolds `cadl.toml`, `src/main.cadl`, `src/utils.cadl`, and `tests/test_basic.cadl`.
- Zero-argument `cadlc_native run`, `build`, and `check` driven by `cadl.toml`.
- Built-in recursive native test runner (`cadlc_native test`), deterministic 4-space formatter (`cadlc_native fmt [--check]`), and local package dependencies (`cadlc_native add <pkg> --path <dir>`).

### v14D — Flagship Playable 3D Game (*Sunlit Meadow: Crystal Dash*)
- Upgraded `packages/cadl-gfx` with Win32 keyboard input (`gfx.key_down`), dynamic window titles (`gfx.set_title`), and a native OpenGL 3.3 Core 2D HUD renderer (`gfx.hud_rect`, `gfx.hud_bar`, `gfx.hud_text`).
- Transformed `examples/sunlit_meadow/` into a 3-level playable 3D game with 12,000 hardware-instanced grass blades, 24h dynamic sky + 2048×2048 PCF shadows, 3D physics + jump pads + solid tree collisions, dash-to-banish Shadow Wisps, combo scoring, 3D spatial audio, live radar minimap, and live hot-reloadable gameplay physics (`meadow_logic.cadl`).

### Verification
- **95/95** unified regression tests passing (`--release --debug --sanitize`), including Stage-1 → Stage-2 → Stage-3 fixed-point bootstrap.

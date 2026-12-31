<p align="center">
  <img src="assets/cadl_logo_dark.png" alt="CADL Logo" width="420" />
</p>

<h1 align="center">CADL v14.5.0</h1>

<p align="center">
  <strong>A fast, memory-safe, self-hosted systems & 3D game-dev language compiling natively to C99 and WebAssembly.</strong><br/>
  Self-hosted native compiler · Generics & <code>Option</code>/<code>Result</code>/<code>?</code> · Web/WASM export · <code>cadl.toml</code> project manager · OpenGL 3.3 Core 3D engine
</p>

<p align="center">
  <a href="https://github.com/CreoxFlow/cadl/releases/latest"><img src="https://img.shields.io/badge/release-v14.5.0-00d2ff?style=flat-square" alt="Release v14.5.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/backend-Native%20C99%20%2B%20WASM-f97316?style=flat-square" alt="C99 + WASM Backend" />
  <img src="https://img.shields.io/badge/tests-95%2F95%20passing-10b981?style=flat-square" alt="95/95 Tests Passing" />
</p>

## Effortless 1-Click Install (Windows)

Download and double-click **[`cadl-setup.exe`](https://github.com/CreoxFlow/cadl/releases/latest/download/cadl-setup.exe)** from the latest release — zero Python and zero GCC/MinGW required.

It automatically:
1. Installs the self-hosted native `cadlc_native.exe` compiler and C99 runtime into `%USERPROFILE%\cadl\bin\`.
2. Adds CADL to your Windows `PATH` automatically.
3. Extracts a bundled TinyCC (`tcc`) fallback automatically so CADL compiles native `.exe` binaries out of the box (and seamlessly uses GCC/Clang when installed).
4. Creates `%USERPROFILE%\Desktop\my_first_cadl\hello.cadl`, compiles & runs it to verify your setup, and opens File Explorer highlighting your first CADL file.

### PowerShell / Linux / macOS
```powershell
# Windows PowerShell
irm https://raw.githubusercontent.com/CreoxFlow/cadl/main/install.ps1 | iex
```
```bash
# Linux / macOS
curl -fsSL https://raw.githubusercontent.com/CreoxFlow/cadl/main/install.sh | bash
```

## What's New in CADL v14.5.0

- **Zero-Dependency Bundled TinyCC (`tcc`) Fallback**: `cadlc_native` automatically discovers a bundled TinyCC (`<exe_dir>/tcc/tcc.exe`) whenever GCC/Clang aren't installed (or when `CADL_CC=tcc` is set) and compiles native `.exe` programs with TinyCC-safe flags. `cadl-setup.exe` now embeds TinyCC directly so CADL runs on a blank Windows machine with zero Python, zero MinGW, and zero `winget`.

### Included from v14.0.0

- **Self-Hosted Native Compiler (`v14A`)**: `compiler_cadl/` compiles itself to a byte-identical Stage-1 → Stage-2 → Stage-3 fixed-point native binary (`cadlc_native`) with full support for `impl` blocks, monomorphized generics, `Option<T>` / `Result<T, E>` + `?` propagation + exhaustive `match`, C header interop (`import "c:math.h";` + `extern fn`), and a content-hashed incremental build cache (~3 ms warm runs).
- **Web & WebAssembly Export (`v14B`)**: Run `cadlc_native build app.cadl --web` (or `cadlc build app.cadl --web --serve`) to compile CADL straight to a browser-ready `index.html` + `index.js` + `index.wasm` bundle via Emscripten, complete with a dark-mode HTML5/WebGL2 shell ready for GitHub Pages or itch.io.
- **Native Project & Package System (`v14C`)**: Built right into `cadlc_native` with zero Python dependency:
  - `cadlc_native new <name>` / `init [name]` — scaffolds `cadl.toml`, `src/main.cadl`, `src/utils.cadl`, and `tests/test_basic.cadl`
  - `cadlc_native run` / `build` / `check` — zero-argument manifest-driven commands
  - `cadlc_native test` — recursive native test discovery & runner (`tests/test_*.cadl`)
  - `cadlc_native fmt [--check]` — deterministic 4-space CADL formatter
  - `cadlc_native add <pkg> --path <dir>` — reusable local package dependencies resolved automatically by `import "<pkg>";`
- **Flagship Playable 3D Game (`v14D` — *Sunlit Meadow: Crystal Dash*)**: A complete 3-level playable 3D OpenGL 3.3 Core game in `examples/sunlit_meadow/` featuring 12,000 hardware-instanced GPU-swaying grass blades, 24h dynamic sky + 2048×2048 PCF shadows, 3D physics + jump pads + solid tree collisions, patrolling Shadow Wisps (dash through them to banish!), 3D spatial audio, an OpenGL 3.3 Core 2D HUD + live radar minimap, and live hot-reloadable physics (`meadow_logic.cadl`) and GLSL shaders.

## Quick Start

```bash
# Create and run a multi-file CADL project natively
cadlc_native new hello_cadl
cd hello_cadl
cadlc_native run
cadlc_native test
cadlc_native fmt --check

# Export to WebAssembly for the browser
cadlc_native build --web
```

### Play the Flagship 3D Game (*Sunlit Meadow: Crystal Dash*)
```powershell
cd examples\sunlit_meadow
cadlc run sunlit_meadow.cadl

# Or launch with live hot-reload (edit meadow_logic.cadl & save while playing!)
cadlc watch --hot meadow_logic.cadl --host sunlit_meadow.cadl
```

## Example: Generics, `impl`, `Result` & `?`

```rust
struct Counter { val: i32 }

impl Counter {
    fn new(start: i32) -> Counter { return Counter { val: start }; }
    fn add(mut self, delta: i32) { self.val = self.val + delta; }
}

fn safe_div(a: i32, b: i32) -> Result<i32, str> {
    if b == 0 { return Err("division by zero"); }
    return Ok(a / b);
}

fn main() -> i32 {
    let mut c = Counter::new(40);
    c.add(2);
    match safe_div(c.val, 2) {
        Ok(v) => println("Result:", v),
        Err(e) => eprintln("Error:", e),
    }
    return 0;
}
```

## Running the Test Suite

```bash
python tests/run_all.py --release --debug --sanitize
```

## License

MIT License — see [LICENSE](LICENSE).

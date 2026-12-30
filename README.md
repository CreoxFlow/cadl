<div align="center">
  <img src="assets/cadl_icon.png" alt="CADL Logo" width="96" />
  <h1>CADL v9.0.0</h1>
  <p><strong>A fast, statically typed general-purpose &amp; 3D game-dev programming language compiled natively to C99.</strong></p>

  <p>
    <img src="https://img.shields.io/badge/version-9.0.0-38bdf8?style=flat-square" alt="Version 9.0.0" />
    <img src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square" alt="MIT License" />
    <img src="https://img.shields.io/badge/backend-Native%20C99%20%2F%20WASM-f59e0b?style=flat-square" alt="Native C99" />
    <img src="https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20macOS-6366f1?style=flat-square" alt="Platforms" />
  </p>
</div>

CADL compiles clean, modern syntax directly to standalone native executables with zero runtime dependencies, a built-in LSP server, a VS Code extension, and a hardware-accelerated 3D OpenGL + PBR + glTF engine.

## Highlights
- **Modern Ergonomics**: `f"..."` format specifiers (`{pi:.2f}`, `{id:04X}`), inclusive ranges (`0..=N`), indexed loops (`for i, v in list`), fixed-size stack arrays (`[T; N]`), labeled `break`/`continue`, `Option<T>`/`Result<T, E>` with `?`, `match`, generics, traits, and deterministic `defer`.
- **Module System**: Namespaced imports (`import math_mod as m`), selective imports (`from math_mod import add, PI`), `pub` visibility enforcement, and automatic diamond-import deduplication.
- **Typed Concurrency**: Bounded thread-safe `chan<T>` channels and `spawn` returning typed `Task<T>` handles.
- **Built-in 3D Game Engine**: Hardware OpenGL 3D rendering, Cook-Torrance PBR with normal/roughness maps and FBO bloom/vignette, a 3D capsule character controller with AABB wall sliding & terrain collision, a zero-dependency `.gltf`/`.glb` model loader with keyframe node animation, and 9-point anchored HUD widgets.
- **Complete Tooling**: `cadlc` CLI (`run`, `build`, `check`, `test`, `fmt`, `doc`, `bench`, `watch`, `doctor`, `lsp`) plus a zero-dependency VS Code `.vsix` extension.

## Quick Start

### Windows (PowerShell)
Requires Python 3.10+ and MinGW-w64 `gcc` on `PATH`.
```powershell
.\install.ps1
cadlc run examples\01_hello_ergonomics.cadl
```

### Linux / macOS
Requires Python 3.10+ and `gcc` or `clang`.
```bash
./install.sh
cadlc run examples/01_hello_ergonomics.cadl
```

## Example
```cadl
import math_mod as m

fn main() {
    let ch: chan<i32> = chan<i32>(8);
    let worker: Task<i32> = spawn {
        let mut sum: i32 = 0;
        for i in 1..=10 { sum = sum + i; }
        ch.send(sum);
        return sum;
    };

    let total = worker.join();
    println(f"Total = {total} | clamped = {m.clamp_i32(total, 0, 50)}");
}
```

## Running the Unified Test Suite
```bash
# Windows / macOS / Linux (Release + Debug + Negative + 3D Builds + LSP)
python3 tests/run_all.py --release --debug

# Linux / macOS with ASan + UBSan + LSan
python3 tests/run_all.py --release --debug --sanitize
```

## Repository Layout
```text
bin/                  # Single-file cadlc.py compiler, CLI, and LSP server
docs/                 # Language tour, 3D engine API, and CLI/tooling docs
editors/vscode/       # VS Code extension source + cadl-language-9.0.0.vsix
examples/             # Ergonomics, concurrency, modules, and live 3D demos
tests/                # Unified regression suite + cross-platform run_all.py
install.ps1           # Windows PowerShell installer
install.sh            # Linux/macOS Bash installer
```

## Documentation
- [Language Tour](docs/LANGUAGE_TOUR.md)
- [3D Engine & HUD Reference](docs/ENGINE_3D.md)
- [CLI, LSP & VS Code Tooling](docs/CLI_AND_TOOLING.md)
- [Changelog](CHANGELOG.md)

## License
Released under the [MIT License](LICENSE).

# CADL CLI, LSP & Editor Tooling

## CLI Commands
| Command | Purpose |
|---|---|
| `cadlc doctor` | Verify Python, C compiler, and compile+run smoke test |
| `cadlc run <file.cadl> [--debug] [--no-cache]` | Compile and execute natively |
| `cadlc build <file.cadl> [-o out] [--debug] [--sanitize]` | Build native binary (or `--target wasm`) |
| `cadlc check <file.cadl>` | Fast static type and module visibility check |
| `cadlc test [dir_or_file]` | Run native `test_*.cadl` files |
| `cadlc fmt [file_or_dir] [--check]` | Format `.cadl` source files |
| `cadlc doc [file_or_dir] [-o out.md|out.html]` | Generate API docs from `///` comments |
| `cadlc bench [file_or_dir]` | Run microbenchmarks |
| `cadlc watch [file_or_dir]` | Rebuild and re-run on save |
| `cadlc lsp` | Start the built-in JSON-RPC 2.0 Language Server on stdio |

## VS Code Extension
Install the pre-built package at `editors/vscode/cadl-language-9.0.0.vsix`:
```bash
code --install-extension editors/vscode/cadl-language-9.0.0.vsix --force
```
Or in VS Code: **Extensions (`Ctrl+Shift+X`) → `...` → Install from VSIX...**.


## Incremental `.o` Cache & Precompiled Headers (v10.0.0)

`cadlc` compiles each CADL module into its own cached `.o` object file and maintains a hashed GCC Precompiled Header (`cadl_rt_<hash>.h.gch`) in `target/cache/`. Editing a single module only recompiles that module and relinks — cutting typical rebuild times to ~55 ms. Pass `--no-cache` to force a clean rebuild, or run `cadlc clean` to purge `target/cache/`.

## Shared Libraries & Live Hot-Reload

```bash
# Build a native shared library (.dll / .so / .dylib)
cadlc build logic.cadl --shared

# Watch and live-reload a shared logic module inside a running host
cadlc watch logic.cadl --hot --host host.cadl
```

## Standalone Native `cadlc` Binary (Zero Python for End Users)

Build a single-file native `cadlc` executable locally (requires `pip install pyinstaller`):

```bash
python3 scripts/build_standalone.py --cadlc bin/cadlc.py --out dist
```

On every `v*` GitHub tag, `.github/workflows/release.yml` automatically builds and smoke-tests `cadlc-windows-x64.exe`, `cadlc-linux-x64`, and `cadlc-macos-arm64` along with `SHA256SUMS.txt`.

## Windows Installer & `.cadl` File Association

`install.ps1` installs the standalone `cadlc-windows-x64.exe` (falling back to `cadlc.py` + `cadlc.cmd`), installs MinGW-w64 if needed, converts `assets/cadl_icon.png` to `cadl.ico` in pure PowerShell, registers the `CADL.File` ProgID (`"CADL Source File"`, CADL logo icon, opens in VS Code when installed), notifies Explorer cleanly via `SHChangeNotify`, and installs `cadl-language-10.0.0.vsix`.

## Benchmarks

Run the CADL vs C/GCC (`-O3 -march=native`) benchmark suite on your machine:

```bash
python3 benchmarks/bench_cadl_vs_c.py bin/cadlc.py
```

# CADL Language Support (v9.0.0)

Official VS Code extension for the **CADL** programming language.

## Features
- **Full Syntax Highlighting**: Keywords (`pub`, `from`, `import`, `match`, `defer`, `spawn`), types (`i32`, `f32`, `vec`, `map`, `chan`, `Task`, `Option`, `Result`), `f"..."` format strings with `{expr:.2f}` specifiers, loop labels (`'outer:`), fixed arrays (`[T; N]`), and 3D engine builtins.
- **20+ Code Snippets**: `fn`, `pubfn`, `main`, `struct`, `enum`, `impl`, `trait`, `match`, `fori`, `forr`, `lfor`, `chan`, `gl3d`, `gltf`, and more.
- **Zero-Dependency `cadlc lsp` Integration**:
  - Real-time compiler diagnostics (type errors, visibility checks, syntax errors)
  - Hover documentation (user `///` doc comments, struct/enum signatures, cross-file modules, and 3D/stdlib builtins)
  - Go-to-Definition (same-file, `mod.item`, `from mod import`, and `Type::method`)
  - Context-aware autocomplete (`mod.`, `vec.`, `chan.`, `Task.`, `Type::`)
  - Outline / Document Symbols & Format Document (`cadlc fmt`)

## Requirements
Install `cadlc` using `install.ps1` (Windows) or `install.sh` (Linux/macOS), or set `cadl.compilerPath` in VS Code Settings.

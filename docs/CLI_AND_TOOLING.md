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

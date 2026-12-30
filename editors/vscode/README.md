# CADL Language Support (v10.1.0)

Turn VS Code into a full CADL IDE with zero external dependencies:

- **One-Click Toolbar & Shortcuts**: Play (`Ctrl+Alt+R` / `Cmd+Alt+R`), Hot-Reload Watch (`Ctrl+Alt+H`), Build Native, Build Shared (`--shared`), Run Tests, Toolchain Doctor, and an interactive **New Project** wizard.
- **Inline CodeLens**: `▶ Run | ⚙ Build | 🔥 Hot Watch` right above `fn main()`, plus `▶ Run Tests` above `fn test_*()`.
- **Richer Editing**: Live Signature Help for CADL v10 core, 3D, raycast, immediate-mode UI, and hot-reload APIs, v10 snippets (`importc`, `uipanel`, `raypick`, `hotreload`), and full `cadlc lsp` support (diagnostics, ownership checks, hover docs, go-to-definition, completion, document symbols, formatting).
- **Zero-Config Binary Detection**: Auto-detects standalone native `cadlc.exe` / `cadlc` before falling back to `cadlc.py`.

## Install
```bash
code --install-extension cadl-language-10.1.0.vsix --force
```

#!/usr/bin/env bash
# CADL v10.0.0 One-Line Linux / macOS Installer
# Run: curl -fsSL https://raw.githubusercontent.com/CreoxFlow/cadl/main/install.sh | bash
set -euo pipefail

REPO_RAW="https://raw.githubusercontent.com/CreoxFlow/cadl/main"
CADL_HOME="$HOME/.cadl"
BIN_DIR="$CADL_HOME/bin"
mkdir -p "$BIN_DIR"

OS_NAME="$(uname -s | tr '[:upper:]' '[:lower:]')"
ARCH_RAW="$(uname -m)"
case "$ARCH_RAW" in
  arm64|aarch64) ARCH="arm64" ;;
  *) ARCH="x64" ;;
esac
case "$OS_NAME" in
  darwin) PLATFORM="macos" ;;
  *) PLATFORM="linux" ;;
esac

ARTIFACT="cadlc-${PLATFORM}-${ARCH}"
RELEASE_URL="https://github.com/CreoxFlow/cadl/releases/latest/download/${ARTIFACT}"

echo ""
echo "=== Installing CADL v10.0.0 Toolchain (${PLATFORM}-${ARCH}) ==="

INSTALLED_STANDALONE=0
if command -v curl >/dev/null 2>&1; then
  if curl -fsSL "$RELEASE_URL" -o "$BIN_DIR/cadlc.tmp" 2>/dev/null && [ -s "$BIN_DIR/cadlc.tmp" ]; then
    mv "$BIN_DIR/cadlc.tmp" "$BIN_DIR/cadlc"
    chmod +x "$BIN_DIR/cadlc"
    INSTALLED_STANDALONE=1
    echo "  [OK] Downloaded standalone native cadlc (${ARTIFACT}, zero Python dependency)"
  else
    rm -f "$BIN_DIR/cadlc.tmp"
  fi
fi

if [ "$INSTALLED_STANDALONE" -eq 0 ]; then
  echo "  Standalone binary not yet published; installing cadlc.py + launcher..."
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
  if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/bin/cadlc.py" ]; then
    cp "$SCRIPT_DIR/bin/cadlc.py" "$BIN_DIR/cadlc.py"
    [ -d "$SCRIPT_DIR/compiler" ] && cp -r "$SCRIPT_DIR/compiler" "$CADL_HOME/compiler"
  elif [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/cadlc.py" ]; then
    cp "$SCRIPT_DIR/cadlc.py" "$BIN_DIR/cadlc.py"
  else
    curl -fsSL "$REPO_RAW/bin/cadlc.py" -o "$BIN_DIR/cadlc.py"
  fi
  cat << 'SHIM' > "$BIN_DIR/cadlc"
#!/usr/bin/env bash
exec python3 "$(dirname "$0")/cadlc.py" "$@"
SHIM
  chmod +x "$BIN_DIR/cadlc"
  echo "  [OK] Installed $BIN_DIR/cadlc"
fi

# Add to PATH in shell profile
for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
  if [ -f "$rc" ] && ! grep -q "$BIN_DIR" "$rc" 2>/dev/null; then
    echo "export PATH=\"$BIN_DIR:\$PATH\"" >> "$rc"
  fi
done
export PATH="$BIN_DIR:$PATH"

# Auto-install VS Code extension if `code` is available
if command -v code >/dev/null 2>&1; then
  TMP_VSIX="$(mktemp /tmp/cadl-XXXXXX.vsix)"
  if curl -fsSL "$REPO_RAW/editors/vscode/cadl-language-9.0.0.vsix" -o "$TMP_VSIX" 2>/dev/null; then
    code --install-extension "$TMP_VSIX" --force >/dev/null 2>&1 && echo "  [OK] Installed CADL VS Code extension" || true
  fi
  rm -f "$TMP_VSIX"
fi

echo ""
"$BIN_DIR/cadlc" doctor
echo ""
echo "CADL installed! Open a new terminal and run: cadlc new my_game"

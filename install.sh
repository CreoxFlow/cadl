#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="${CADL_INSTALL_DIR:-$HOME/.cadl/bin}"
SKIP_VSIX=0

for arg in "$@"; do
    case "$arg" in
        --skip-vsix) SKIP_VSIX=1 ;;
        --dir=*) INSTALL_DIR="${arg#*=}" ;;
        -h|--help)
            echo "Usage: ./install.sh [--dir=/path/to/bin] [--skip-vsix]"
            exit 0
            ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CADLC_SRC="$SCRIPT_DIR/bin/cadlc.py"
[ -f "$CADLC_SRC" ] || CADLC_SRC="$SCRIPT_DIR/cadlc.py"

VSIX_SRC="$SCRIPT_DIR/editors/vscode/cadl-language-9.0.0.vsix"
[ -f "$VSIX_SRC" ] || VSIX_SRC="$SCRIPT_DIR/cadl-language-9.0.0.vsix"

if [ ! -f "$CADLC_SRC" ]; then
    echo "Error: cadlc.py not found in bin/cadlc.py or next to install.sh" >&2
    exit 1
fi

echo "Installing CADL v9.0.0 to $INSTALL_DIR ..."
mkdir -p "$INSTALL_DIR"
cp "$CADLC_SRC" "$INSTALL_DIR/cadlc.py"
chmod +x "$INSTALL_DIR/cadlc.py"

cat > "$INSTALL_DIR/cadlc" << 'SHIM_EOF'
#!/usr/bin/env bash
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$DIR/cadlc.py" "$@"
SHIM_EOF
chmod +x "$INSTALL_DIR/cadlc"

PATH_LINE="export PATH=\"$INSTALL_DIR:\$PATH\""
for rc in "$HOME/.bashrc" "$HOME/.zshrc" "$HOME/.profile"; do
    if [ -f "$rc" ]; then
        if ! grep -Fq "$INSTALL_DIR" "$rc"; then
            printf '\n# CADL Toolchain\n%s\n' "$PATH_LINE" >> "$rc"
            echo "Added $INSTALL_DIR to $rc"
        fi
    fi
done
export PATH="$INSTALL_DIR:$PATH"

if [ "$SKIP_VSIX" -eq 0 ] && [ -f "$VSIX_SRC" ]; then
    if command -v code >/dev/null 2>&1; then
        echo "Installing VS Code extension ($VSIX_SRC) ..."
        code --install-extension "$VSIX_SRC" --force || true
    else
        echo "Note: VS Code CLI ('code') not found on PATH. Install $VSIX_SRC manually if desired."
    fi
fi

echo ""
echo "Running 'cadlc doctor'..."
"$INSTALL_DIR/cadlc" doctor
echo ""
echo "CADL v9.0.0 installation complete! Restart your shell or run: export PATH=\"$INSTALL_DIR:\$PATH\""

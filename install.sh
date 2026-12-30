#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="${CADL_INSTALL_DIR:-$HOME/.cadl/bin}"
REPO_RAW_BASE="${CADL_REPO_RAW_BASE:-https://raw.githubusercontent.com/CreoxFlow/cadl/main}"
SKIP_VSIX=0

for arg in "$@"; do
    case "$arg" in
        --skip-vsix) SKIP_VSIX=1 ;;
        --dir=*) INSTALL_DIR="${arg#*=}" ;;
        -h|--help)
            echo "Usage: ./install.sh [--dir=/path/to/bin] [--skip-vsix]"
            echo "   or: curl -fsSL https://raw.githubusercontent.com/CreoxFlow/cadl/main/install.sh | bash"
            exit 0
            ;;
    esac
done

download_file() {
    local url="$1"
    local dst="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$url" -o "$dst"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$dst" "$url"
    else
        echo "Error: curl or wget is required for remote install." >&2
        exit 1
    fi
}

echo "=== CADL v9.0.0 Installer ==="

# Check prerequisites
if ! command -v python3 >/dev/null 2>&1; then
    echo "Warning: python3 not found. Please install Python 3.10+ first." >&2
fi
if ! command -v gcc >/dev/null 2>&1 && ! command -v clang >/dev/null 2>&1; then
    echo "Warning: No C compiler (gcc/clang) found on PATH." >&2
    if [ "$(uname -s)" = "Darwin" ]; then
        echo "  Install with: xcode-select --install" >&2
    else
        echo "  Install with: sudo apt install build-essential   (Ubuntu/Debian)" >&2
    fi
fi

SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

mkdir -p "$INSTALL_DIR"

# Locate local cadlc.py or download directly from GitHub
CADLC_SRC=""
if [ -n "$SCRIPT_DIR" ]; then
    if [ -f "$SCRIPT_DIR/bin/cadlc.py" ]; then
        CADLC_SRC="$SCRIPT_DIR/bin/cadlc.py"
    elif [ -f "$SCRIPT_DIR/cadlc.py" ]; then
        CADLC_SRC="$SCRIPT_DIR/cadlc.py"
    fi
fi

if [ -n "$CADLC_SRC" ]; then
    echo "Copying cadlc.py from $CADLC_SRC ..."
    cp "$CADLC_SRC" "$INSTALL_DIR/cadlc.py"
else
    echo "Downloading cadlc.py from $REPO_RAW_BASE/bin/cadlc.py ..."
    download_file "$REPO_RAW_BASE/bin/cadlc.py" "$INSTALL_DIR/cadlc.py"
fi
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

# Install VS Code extension (.vsix)
if [ "$SKIP_VSIX" -eq 0 ]; then
    VSIX_DST="$INSTALL_DIR/cadl-language-9.0.0.vsix"
    VSIX_SRC=""
    if [ -n "$SCRIPT_DIR" ]; then
        if [ -f "$SCRIPT_DIR/editors/vscode/cadl-language-9.0.0.vsix" ]; then
            VSIX_SRC="$SCRIPT_DIR/editors/vscode/cadl-language-9.0.0.vsix"
        elif [ -f "$SCRIPT_DIR/cadl-language-9.0.0.vsix" ]; then
            VSIX_SRC="$SCRIPT_DIR/cadl-language-9.0.0.vsix"
        fi
    fi
    if [ -n "$VSIX_SRC" ]; then
        cp "$VSIX_SRC" "$VSIX_DST"
    else
        download_file "$REPO_RAW_BASE/editors/vscode/cadl-language-9.0.0.vsix" "$VSIX_DST" || true
    fi
    if [ -f "$VSIX_DST" ] && command -v code >/dev/null 2>&1; then
        echo "Installing VS Code extension..."
        code --install-extension "$VSIX_DST" --force >/dev/null 2>&1 || true
        echo "VS Code extension installed!"
    elif [ -f "$VSIX_DST" ]; then
        echo "Note: VS Code CLI ('code') not found. Install $VSIX_DST manually from Extensions -> Install from VSIX."
    fi
fi

echo ""
echo "Running 'cadlc doctor'..."
"$INSTALL_DIR/cadlc" doctor
echo ""
echo "CADL v9.0.0 is ready! Start coding in 10 seconds:"
echo "  export PATH=\"$INSTALL_DIR:\$PATH\""
echo "  cadlc init hello_cadl && cd hello_cadl && cadlc run"

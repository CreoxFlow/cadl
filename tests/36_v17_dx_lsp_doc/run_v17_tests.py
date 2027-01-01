#!/usr/bin/env python3
"""CADL v17.0.0 Verification Suite — Rust-Style Diagnostics, cadlc doc, cadlc fmt, and LSP v2 (26 packages)."""

import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IS_WIN = platform.system() == "Windows"
CADLC = ROOT / ("cadlc_native.exe" if IS_WIN else "cadlc_native")

sys.path.insert(0, str(ROOT))
from compiler.lsp import CadlLspServer, _path_to_uri  # noqa: E402


def main():
    assert CADLC.exists(), f"Missing native compiler: {CADLC}"
    print("[v17.0] Testing Rust-style diagnostics, cadlc doc, cadlc fmt, and LSP v2 (26 packages)...")

    # 1. Verify v17.0.0 version banner
    ver = subprocess.run([str(CADLC), "version"], cwd=str(ROOT), capture_output=True, text=True, check=True).stdout.strip()
    assert "v17.0.0" in ver, f"Expected v17.0.0 in version banner, got: {ver}"
    print(f"  [OK] Version banner: {ver}")

    with tempfile.TemporaryDirectory(prefix="cadl_v17_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)

        # 2. Rust-style compiler diagnostics (source snippet + caret underline + = help:)
        bad_file = td_path / "bad_diag.cadl"
        bad_file.write_text(
            "fn main() -> i32 {\n"
            "    let score: i32 = 10;\n"
            "    return scroe;\n"
            "}\n",
            encoding="utf-8",
        )
        p_err = subprocess.run([str(CADLC), "check", str(bad_file)], cwd=str(ROOT), capture_output=True, text=True)
        err_out = p_err.stderr + p_err.stdout
        assert p_err.returncode != 0, "Expected check to fail on undefined identifier"
        assert " --> " in err_out and "3 |     return scroe;" in err_out, f"Missing Rust-style snippet:\n{err_out}"
        assert "^" in err_out and "= help:" in err_out, f"Missing caret underline or fix-it hint:\n{err_out}"
        print("  [OK] Rust-style diagnostics (source snippet, caret underline, = help: fix-it hint)")

        # 3. cadlc doc (auto-generated HTML API docs from /// comments)
        doc_src = td_path / "demo_api.cadl"
        doc_src.write_text(
            "/// Computes damage after armor mitigation.\n"
            "/// Returns at least 1 damage.\n"
            "pub fn calc_damage(raw: i32, armor: i32) -> i32 {\n"
            "    let d: i32 = raw - armor;\n"
            "    if d < 1 { return 1; }\n"
            "    return d;\n"
            "}\n",
            encoding="utf-8",
        )
        docs_out = td_path / "docs_html"
        p_doc = subprocess.run(
            [str(CADLC), "doc", str(doc_src), "--out", str(docs_out)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        idx_html = (docs_out / "index.html").read_text(encoding="utf-8")
        assert "calc_damage" in idx_html and "Computes damage after armor mitigation." in idx_html
        assert "filterDocs" in idx_html, "Expected searchable HTML doc page"
        print(f"  [OK] cadlc doc ({p_doc.stdout.strip()})")

        # 4. cadlc fmt + --check
        fmt_file = td_path / "messy.cadl"
        fmt_file.write_text("fn main()->i32{\nlet x:i32=1;\nreturn x;\n}\n", encoding="utf-8")
        subprocess.run([str(CADLC), "fmt", str(fmt_file)], cwd=str(ROOT), capture_output=True, text=True, check=True)
        p_chk = subprocess.run([str(CADLC), "fmt", "--check", str(fmt_file)], cwd=str(ROOT), capture_output=True, text=True)
        assert p_chk.returncode == 0, f"cadlc fmt --check failed after formatting:\n{p_chk.stdout}\n{p_chk.stderr}"
        print("  [OK] cadlc fmt & cadlc fmt --check")

        # 5. LSP v2: 26-package autocomplete, hover docs, and cross-file go-to-definition
        lsp = CadlLspServer()
        app_file = td_path / "app.cadl"
        app_src = (
            'import "cadl-http";\n'
            'import "cadl-crypto";\n'
            'import "cadl-input";\n'
            '\n'
            'fn main() -> i32 {\n'
            '    let h = crypto_sha256("abc");\n'
            '    let r = http_route_match("/api/:id", "/api/7");\n'
            '    return 0;\n'
            '}\n'
        )
        app_file.write_text(app_src, encoding="utf-8")
        uri = _path_to_uri(str(app_file))
        lsp.docs[uri] = app_src
        lsp.symbols[str(app_file)] = lsp._parse_symbol_table(str(app_file), app_src)

        comps = lsp._completions(uri, 5, 18)
        labels = {c["label"] for c in comps}
        assert len(lsp.pkg_meta) >= 26, f"Expected >=26 indexed official packages, got {len(lsp.pkg_meta)}"
        for expected_sym in ("crypto_sha256", "http_route_match", "ws_accept_key", "sql_exec", "cli_parse", "input_bind_key"):
            assert expected_sym in labels, f"Missing LSP v2 completion for {expected_sym}"

        hov = lsp._hover(uri, 5, 15)  # cursor on crypto_sha256
        assert hov is not None and "cadl-crypto" in hov["contents"]["value"] and "crypto_sha256" in hov["contents"]["value"]

        defn = lsp._definition(uri, 6, 15)  # cursor on http_route_match
        assert defn is not None and "cadl-http" in defn["uri"] and defn["uri"].endswith("lib.cadl")
        print(f"  [OK] LSP v2 ({len(lsp.pkg_meta)} official packages indexed, {len(lsp.pkg_symbols)} pub fns, hover & cross-file go-to-def)")

    print("PASS: CADL v17.0.0 Developer Experience & General-Purpose Power")


if __name__ == "__main__":
    main()

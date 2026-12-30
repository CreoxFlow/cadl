#!/usr/bin/env python3
"""Automated end-to-end LSP test suite for cadlc v8.9.0."""
import json
import os
import subprocess
import sys
import tempfile
import urllib.parse


def path_to_uri(p: str) -> str:
    ap = os.path.abspath(p).replace("\\", "/")
    if not ap.startswith("/"):
        ap = "/" + ap
    return "file://" + urllib.parse.quote(ap, safe="/:")


class LspClient:
    def __init__(self, cadlc_path: str):
        self.proc = subprocess.Popen(
            [sys.executable, cadlc_path, "lsp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.next_id = 1
        self.notifications = []

    def send(self, obj: dict):
        body = json.dumps(obj).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        self.proc.stdin.write(header + body)
        self.proc.stdin.flush()

    def recv(self) -> dict:
        headers = {}
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("LSP server closed stdout unexpectedly")
            s = line.decode("ascii").strip()
            if not s:
                break
            k, v = s.split(":", 1)
            headers[k.strip().lower()] = v.strip()
        length = int(headers["content-length"])
        body = self.proc.stdout.read(length)
        return json.loads(body.decode("utf-8"))

    def request(self, method: str, params: dict) -> dict:
        rid = self.next_id
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = self.recv()
            if msg.get("id") == rid:
                return msg.get("result")
            self.notifications.append(msg)

    def notify(self, method: str, params: dict):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def wait_diag(self, uri: str) -> list:
        for i, n in enumerate(self.notifications):
            if n.get("method") == "textDocument/publishDiagnostics" and n["params"]["uri"] == uri:
                self.notifications.pop(i)
                return n["params"]["diagnostics"]
        while True:
            msg = self.recv()
            if msg.get("method") == "textDocument/publishDiagnostics" and msg["params"]["uri"] == uri:
                return msg["params"]["diagnostics"]
            self.notifications.append(msg)

    def close(self):
        try:
            self.request("shutdown", {})
            self.notify("exit", {})
            self.proc.wait(timeout=3)
        except Exception:
            self.proc.kill()


def main():
    cadlc = sys.argv[1] if len(sys.argv) > 1 else os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "cadlc.py"))
    with tempfile.TemporaryDirectory(prefix="cadl_lsp_test_") as td:
        mod_path = os.path.join(td, "helper_mod.cadl")
        main_path = os.path.join(td, "main_lsp.cadl")

        mod_src = (
            "/// Multiply an integer by two.\n"
            "pub fn double_it(x: i32) -> i32 {\n"
            "    return x * 2;\n"
            "}\n"
            "\n"
            "/// Shared magic constant.\n"
            "pub const MAGIC: i32 = 42;\n"
            "\n"
            "fn secret_fn() -> i32 {\n"
            "    return 99;\n"
            "}\n"
        )
        main_src = (
            "import helper_mod\n"
            "from helper_mod import MAGIC\n"
            "\n"
            "/// Compute player damage.\n"
            "fn calc_damage(base: i32) -> i32 {\n"
            "    return helper_mod.double_it(base) + MAGIC;\n"
            "}\n"
            "\n"
            "fn main() {\n"
            "    let dmg: i32 = calc_damage(10);\n"
            "    let ch: chan<i32> = chan<i32>(4);\n"
            "    let _ = helper_mod.double_it(dmg);\n"
            "    gl_camera(70.0, 0.0, 2.0, 5.0, 0.0, 0.0, 0.0);\n"
            "}\n"
        )
        with open(mod_path, "w", encoding="utf-8") as f:
            f.write(mod_src)
        with open(main_path, "w", encoding="utf-8") as f:
            f.write(main_src)

        client = LspClient(cadlc)
        try:
            # 1. Initialize
            init_res = client.request("initialize", {"processId": os.getpid(), "rootUri": path_to_uri(td), "capabilities": {}})
            assert init_res["serverInfo"]["version"] == "10.0.0", f"Unexpected version: {init_res}"
            assert init_res["capabilities"]["hoverProvider"] is True
            assert init_res["capabilities"]["definitionProvider"] is True
            assert init_res["capabilities"]["documentSymbolProvider"] is True
            client.notify("initialized", {})

            # 2. didOpen clean file -> 0 diagnostics
            main_uri = path_to_uri(main_path)
            mod_uri = path_to_uri(mod_path)
            client.notify("textDocument/didOpen", {
                "textDocument": {"uri": main_uri, "languageId": "cadl", "version": 1, "text": main_src}
            })
            diags = client.wait_diag(main_uri)
            assert diags == [], f"Expected 0 diagnostics on valid file, got: {diags}"

            # 3. Hover on user function with /// doc comment (`calc_damage` on line 9)
            h_user = client.request("textDocument/hover", {
                "textDocument": {"uri": main_uri}, "position": {"line": 9, "character": 22}
            })
            assert h_user and "Compute player damage." in h_user["contents"]["value"], f"Missing doc hover: {h_user}"

            # 4. Hover on cross-file `helper_mod.double_it` (line 5, col 28)
            h_mod = client.request("textDocument/hover", {
                "textDocument": {"uri": main_uri}, "position": {"line": 5, "character": 28}
            })
            assert h_mod and "Multiply an integer by two." in h_mod["contents"]["value"], f"Missing mod hover: {h_mod}"

            # 5. Hover on builtin `gl_camera` (line 12, col 8)
            h_builtin = client.request("textDocument/hover", {
                "textDocument": {"uri": main_uri}, "position": {"line": 12, "character": 8}
            })
            assert h_builtin and "fov_deg" in h_builtin["contents"]["value"], f"Missing builtin hover: {h_builtin}"

            # 6. Go-to-definition same file (`calc_damage` line 9 -> line 4)
            d_local = client.request("textDocument/definition", {
                "textDocument": {"uri": main_uri}, "position": {"line": 9, "character": 22}
            })
            assert d_local and d_local["uri"] == main_uri and d_local["range"]["start"]["line"] == 4, f"Bad local def: {d_local}"

            # 7. Go-to-definition cross-file `helper_mod.double_it` (line 5 -> helper_mod.cadl line 1)
            d_mod = client.request("textDocument/definition", {
                "textDocument": {"uri": main_uri}, "position": {"line": 5, "character": 28}
            })
            assert d_mod and d_mod["uri"] == mod_uri and d_mod["range"]["start"]["line"] == 1, f"Bad cross-file def: {d_mod}"

            # 8. Go-to-definition cross-file `from helper_mod import MAGIC` (line 5, col 42 -> helper_mod.cadl line 6)
            d_from = client.request("textDocument/definition", {
                "textDocument": {"uri": main_uri}, "position": {"line": 5, "character": 42}
            })
            assert d_from and d_from["uri"] == mod_uri and d_from["range"]["start"]["line"] == 6, f"Bad from-import def: {d_from}"

            # 9. Dot completion on `helper_mod.` (only pub items: double_it, MAGIC; NOT secret_fn)
            c_mod = client.request("textDocument/completion", {
                "textDocument": {"uri": main_uri}, "position": {"line": 5, "character": 22}
            })
            labels = {it["label"] for it in c_mod["items"]}
            assert "double_it" in labels and "MAGIC" in labels and "secret_fn" not in labels, f"Bad mod completions: {labels}"

            # 10. Document symbols
            syms = client.request("textDocument/documentSymbol", {"textDocument": {"uri": main_uri}})
            sym_names = [s["name"] for s in syms]
            assert "calc_damage" in sym_names and "main" in sym_names, f"Bad doc symbols: {sym_names}"

            # 11. Real-time diagnostics on broken edit (type mismatch)
            broken_src = main_src.replace("calc_damage(10)", '"not_an_int"')
            client.notify("textDocument/didChange", {
                "textDocument": {"uri": main_uri, "version": 2},
                "contentChanges": [{"text": broken_src}],
            })
            diags_err = client.wait_diag(main_uri)
            assert len(diags_err) == 1 and diags_err[0]["severity"] == 1, f"Expected 1 error diag, got: {diags_err}"
            assert diags_err[0]["range"]["start"]["line"] == 9, f"Expected error on line 9, got: {diags_err}"

            print("ALL CADL 9.0.0 LSP TESTS PASSED (11/11 checks)!")
        finally:
            client.close()


if __name__ == "__main__":
    main()

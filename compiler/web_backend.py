"""CADL v14B WebAssembly / WebGL2 Export Backend (Emscripten C99 -> WASM + HTML5 Shell)."""
import http.server
import os
import shutil
import socketserver
import subprocess
import sys
import time
import webbrowser
from typing import List, Optional, Tuple


CADL_WEB_SHELL_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>__TITLE__ — CADL WebAssembly</title>
  <style>
    :root {
      --bg: #0b0f17;
      --panel: #111827;
      --border: #1f2937;
      --text: #e5e7eb;
      --muted: #9ca3af;
      --cyan: #06b6d4;
      --amber: #f59e0b;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      background: radial-gradient(circle at 20% 0%, rgba(6,182,212,0.12), transparent 45%),
                  radial-gradient(circle at 85% 100%, rgba(245,158,11,0.10), transparent 45%),
                  var(--bg);
      color: var(--text);
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      display: flex;
      flex-direction: column;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 12px 20px;
      background: rgba(17, 24, 39, 0.85);
      border-bottom: 1px solid var(--border);
      backdrop-filter: blur(8px);
    }
    .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; letter-spacing: 0.02em; }
    .badge {
      font-size: 11px;
      font-weight: 600;
      padding: 2px 8px;
      border-radius: 999px;
      color: var(--cyan);
      border: 1px solid rgba(6, 182, 212, 0.45);
      background: rgba(6, 182, 212, 0.1);
    }
    .controls { display: flex; gap: 8px; align-items: center; }
    .status { font-size: 12px; color: var(--muted); margin-right: 6px; }
    button {
      background: #1f2937;
      color: var(--text);
      border: 1px solid #374151;
      border-radius: 6px;
      padding: 6px 12px;
      font-size: 12px;
      cursor: pointer;
    }
    button:hover { border-color: var(--cyan); color: #fff; }
    main {
      flex: 1;
      display: flex;
      flex-direction: column;
      align-items: center;
      padding: 20px;
      gap: 16px;
      max-width: 1160px;
      width: 100%;
      margin: 0 auto;
    }
    .stage {
      width: 100%;
      display: __STAGE_DISPLAY__;
      justify-content: center;
    }
    canvas#canvas {
      width: 100%;
      max-width: 1024px;
      aspect-ratio: 16 / 9;
      background: #000;
      border: 1px solid var(--border);
      border-radius: 10px;
      box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45);
      outline: none;
    }
    .console-wrap {
      width: 100%;
      max-width: 1024px;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      overflow: hidden;
    }
    .console-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 8px 14px;
      background: rgba(15, 23, 42, 0.9);
      border-bottom: 1px solid var(--border);
      font-size: 12px;
      color: var(--muted);
    }
    pre#output {
      margin: 0;
      padding: 14px;
      min-height: 160px;
      max-height: 360px;
      overflow: auto;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 13px;
      line-height: 1.5;
      color: #d1fae5;
      white-space: pre-wrap;
    }
    footer {
      text-align: center;
      padding: 10px;
      font-size: 12px;
      color: var(--muted);
    }
    footer a { color: var(--cyan); text-decoration: none; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <span>CADL</span>
      <span class="badge">WebAssembly</span>
      <span style="color: var(--muted); font-weight: 500;">__TITLE__</span>
    </div>
    <div class="controls">
      <span id="status" class="status">Loading WASM...</span>
      <button id="btn-fs" style="display: __STAGE_DISPLAY__;">Fullscreen</button>
      <button id="btn-clear">Clear Output</button>
    </div>
  </header>
  <main>
    <div class="stage">
      <canvas id="canvas" oncontextmenu="event.preventDefault()" tabindex="-1"></canvas>
    </div>
    <div class="console-wrap">
      <div class="console-bar">
        <span>stdout / stderr</span>
        <span>Compiled to C99 → WebAssembly via CADL v14</span>
      </div>
      <pre id="output"></pre>
    </div>
  </main>
  <footer>Built with <a href="https://github.com/CreoxFlow/cadl" target="_blank" rel="noopener">CADL</a></footer>
  <script>
    const outEl = document.getElementById("output");
    const statusEl = document.getElementById("status");
    const canvasEl = document.getElementById("canvas");
    document.getElementById("btn-clear").onclick = () => { outEl.textContent = ""; };
    document.getElementById("btn-fs").onclick = () => {
      if (canvasEl && canvasEl.requestFullscreen) canvasEl.requestFullscreen();
    };
    var Module = {
      canvas: canvasEl,
      print: function(text) {
        outEl.textContent += text + "\n";
        outEl.scrollTop = outEl.scrollHeight;
      },
      printErr: function(text) {
        outEl.textContent += "[stderr] " + text + "\n";
        outEl.scrollTop = outEl.scrollHeight;
      },
      setStatus: function(text) {
        statusEl.textContent = text || "Running";
      },
      onRuntimeInitialized: function() {
        statusEl.textContent = "Ready";
      }
    };
  </script>
  {{{ SCRIPT }}}
</body>
</html>
"""


def find_emcc() -> Optional[str]:
    for name in ("emcc", "emcc.bat"):
        found = shutil.which(name)
        if found:
            return found
    emsdk = os.environ.get("EMSDK", "")
    if emsdk:
        for rel in (
            os.path.join("upstream", "emscripten", "emcc.bat"),
            os.path.join("upstream", "emscripten", "emcc"),
        ):
            cand = os.path.join(emsdk, rel)
            if os.path.isfile(cand):
                return cand
    return None


def uses_webgl_graphics(c_code: str) -> bool:
    markers = ("glfwInit", "glfwCreateWindow", "glClear(", "cadl_gfx_", "cadl_win_open")
    return any(m in c_code for m in markers)


def make_web_shell_html(title: str, has_graphics: bool) -> str:
    stage_display = "flex" if has_graphics else "none"
    return (
        CADL_WEB_SHELL_HTML
        .replace("__TITLE__", title)
        .replace("__STAGE_DISPLAY__", stage_display)
    )


def _emcc_flags(c_file: str, shell_file: str, out_html: str, has_graphics: bool) -> List[str]:
    flags = [
        "-O2",
        "-std=c99",
        "-sALLOW_MEMORY_GROWTH=1",
        "-sEXPORTED_RUNTIME_METHODS=[\"ccall\",\"cwrap\"]",
    ]
    if has_graphics:
        flags += ["-sUSE_WEBGL2=1", "-sFULL_ES3=1", "-sUSE_GLFW=3", "-sEXIT_RUNTIME=0"]
    flags += ["--shell-file", shell_file, c_file, "-o", out_html]
    return flags


def serve_web_dir(out_dir: str, port: int = 8080) -> None:
    os.chdir(out_dir)
    handler = http.server.SimpleHTTPRequestHandler
    with socketserver.TCPServer(("127.0.0.1", port), handler) as httpd:
        url = f"http://127.0.0.1:{port}/index.html"
        print(f"[cadlc web] Serving {out_dir} at {url} (Ctrl+C to stop)")
        try:
            webbrowser.open(url)
        except Exception:
            pass
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n[cadlc web] Server stopped.")


def build_web_target(
    c_code: str,
    stem: str,
    out_flag: Optional[str],
    frontend_ms: float,
    file_count: int,
    serve: bool = False,
    port: int = 8080,
) -> Tuple[bool, str]:
    """Emit a WebAssembly/WebGL2 bundle and compile via Emscripten if available.

    Returns (compiled_with_emcc, out_dir).
    """
    if out_flag:
        if out_flag.lower().endswith(".html"):
            out_html = os.path.abspath(out_flag)
            out_dir = os.path.dirname(out_html)
        else:
            out_dir = os.path.abspath(out_flag)
            out_html = os.path.join(out_dir, "index.html")
    else:
        out_dir = os.path.abspath(os.path.join("dist_web", stem))
        out_html = os.path.join(out_dir, "index.html")

    os.makedirs(out_dir, exist_ok=True)
    has_gfx = uses_webgl_graphics(c_code)

    c_file = os.path.join(out_dir, f"{stem}_web.c")
    shell_file = os.path.join(out_dir, "cadl_web_shell.html")
    with open(c_file, "w", encoding="utf-8") as f:
        f.write(c_code)
    with open(shell_file, "w", encoding="utf-8") as f:
        f.write(make_web_shell_html(stem, has_gfx))

    flags = _emcc_flags(os.path.basename(c_file), "cadl_web_shell.html", os.path.basename(out_html), has_gfx)
    emcc_cmdline = "emcc " + " ".join(flags)

    # Emit helper build scripts for GitHub Actions / local Emscripten
    with open(os.path.join(out_dir, "build_web.ps1"), "w", encoding="utf-8") as f:
        f.write(f"# Run after activating emsdk (emsdk_env.ps1)\n{emcc_cmdline}\n")
    with open(os.path.join(out_dir, "build_web.sh"), "w", encoding="utf-8") as f:
        f.write(f"#!/usr/bin/env bash\nset -e\n{emcc_cmdline}\n")

    emcc = find_emcc()
    if not emcc:
        print(f"[cadlc web] Emitted web bundle in {out_dir}")
        print(f"             checked {file_count} file(s) in {frontend_ms:.2f} ms | emcc not found on PATH")
        print("  To compile to .wasm + index.html, install Emscripten (https://emscripten.org) and run:")
        print(f"    cd \"{out_dir}\" && {emcc_cmdline}")
        return False, out_dir

    t0 = time.perf_counter()
    full_cmd = [emcc] + _emcc_flags(c_file, shell_file, out_html, has_gfx)
    res = subprocess.run(full_cmd, cwd=out_dir, capture_output=True, text=True)
    em_ms = (time.perf_counter() - t0) * 1000.0
    if res.returncode != 0:
        print("Error: Emscripten (emcc) failed while building WebAssembly target:", file=sys.stderr)
        if res.stdout:
            print(res.stdout, file=sys.stderr)
        if res.stderr:
            print(res.stderr, file=sys.stderr)
        sys.exit(res.returncode)

    wasm_path = os.path.splitext(out_html)[0] + ".wasm"
    wasm_kb = (os.path.getsize(wasm_path) / 1024.0) if os.path.isfile(wasm_path) else 0.0
    gfx_tag = " [WebGL2]" if has_gfx else " [WASM]"
    print(f"[cadlc web] Built {out_html} ({wasm_kb:.1f} KB wasm){gfx_tag}")
    print(f"             checked {file_count} file(s) in {frontend_ms:.2f} ms | emcc build in {em_ms:.1f} ms")
    if serve:
        serve_web_dir(out_dir, port=port)
    return True, out_dir

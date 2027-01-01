"""CADL Built-in Language Server Protocol (LSP) Server."""
import json
import os
import re
import sys
import urllib.parse
from typing import Dict, List, Optional, Set, Tuple

from .ast import *
from .errors import CadlError
from .lexer import KEYWORDS, lex
from .loader import _find_project_root, _resolve_pkg_entry_from_dir, load_program
from .ownership import OwnershipChecker
from .parser import Parser
from .project import BUILTIN_PACKAGES, format_cadl_source
from .typecheck import BUILTIN_SIGS, NUMERIC_TYPES, PRIMITIVE_TYPES, TypeChecker

def _uri_to_path(uri: str) -> str:
    import urllib.parse
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme != "file":
        return uri
    path = urllib.parse.unquote(parsed.path)
    # Handle Windows file:///C:/... URIs
    if os.name == "nt" and len(path) >= 3 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return os.path.abspath(path)


def _path_to_uri(path: str) -> str:
    import urllib.parse
    abs_p = os.path.abspath(path).replace("\\", "/")
    if not abs_p.startswith("/"):
        abs_p = "/" + abs_p
    return "file://" + urllib.parse.quote(abs_p, safe="/:")


def _word_at(text: str, line_idx: int, col_idx: int) -> Tuple[str, str]:
    """Return (word_under_cursor, line_prefix_up_to_cursor)."""
    lines = text.splitlines()
    if line_idx < 0 or line_idx >= len(lines):
        return "", ""
    line = lines[line_idx]
    col_idx = max(0, min(col_idx, len(line)))
    start = col_idx
    while start > 0 and (line[start - 1].isalnum() or line[start - 1] == "_"):
        start -= 1
    end = col_idx
    while end < len(line) and (line[end].isalnum() or line[end] == "_"):
        end += 1
    return line[start:end], line[:col_idx]


def _lsp_send(msg: Dict[str, object]):
    import json as _json
    raw = _json.dumps(msg, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
    sys.stdout.buffer.write(header + raw)
    sys.stdout.buffer.flush()


def _lsp_read() -> Optional[Dict[str, object]]:
    import json as _json
    headers: Dict[str, str] = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        s = line.decode("ascii", errors="replace").strip()
        if not s:
            break
        if ":" in s:
            k, v = s.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    cl = int(headers.get("content-length", "0"))
    if cl <= 0:
        return None
    body = sys.stdin.buffer.read(cl)
    if not body:
        return None
    return _json.loads(body.decode("utf-8"))


_LSP_BUILTIN_DOCS: Dict[str, Tuple[str, str]] = {
    "print": ("print(args...)", "Print values to stdout without a trailing newline."),
    "println": ("println(args...)", "Print values to stdout followed by a newline."),
    "assert": ("assert(cond: bool, msg?: str)", "Abort with a diagnostic message if `cond` is false."),
    "chan": ("chan<T>(capacity: i32) -> chan<T>", "Create a thread-safe bounded typed channel. Methods: `.send(v)`, `.recv()`, `.try_recv()`, `.close()`."),
    "spawn": ("spawn(|| -> T { ... }) -> Task<T>", "Spawn a background worker thread returning a typed `Task<T>` handle. Call `.join()` to await its result."),
    "gl_open": ("gl_open(title: str, width: i32, height: i32) -> bool", "Open a hardware-accelerated OpenGL 3D window."),
    "gl_begin": ("gl_begin(r: f32, g: f32, b: f32) -> void", "Begin a 3D frame and clear the framebuffer (automatically binds the post-processing FBO when bloom/vignette is enabled)."),
    "gl_end": ("gl_end() -> void", "Finish the frame, resolve post-processing if enabled, and swap buffers."),
    "gl_camera": ("gl_camera(fov_deg: f32, ex: f32, ey: f32, ez: f32, tx: f32, ty: f32, tz: f32) -> void", "Set the 3D perspective camera: `fov_deg` first, followed by eye position `(ex, ey, ez)` and look-at target `(tx, ty, tz)`."),
    "gl_cube": ("gl_cube(x, y, z, sx, sy, sz, rx, ry, rz: f32, rgb: i32) -> void", "Draw a 3D box at `(x,y,z)` with scale `(sx,sy,sz)`, Euler rotation `(rx,ry,rz)`, and hex color `rgb`."),
    "gl_sphere": ("gl_sphere(x, y, z, radius: f32, rgb: i32) -> void", "Draw a 3D UV sphere at `(x,y,z)` with `radius` and hex color `rgb`."),
    "gl_pbr_init": ("gl_pbr_init() -> i32", "Compile and initialize the built-in Cook-Torrance PBR shader with shadow mapping, normal maps, and roughness maps."),
    "gl_pbr_use": ("gl_pbr_use(id: i32, cx, cy, cz, lx, ly, lz: f32) -> void", "Activate the PBR shader with camera position `(cx,cy,cz)` and directional light direction `(lx,ly,lz)`."),
    "gl_pbr_material": ("gl_pbr_material(id: i32, metallic, roughness, ao, shadow_strength: f32) -> void", "Set PBR surface material parameters."),
    "gl_point_light": ("gl_point_light(slot: i32, x, y, z: f32, rgb: i32, intensity: f32, radius: f32) -> void", "Configure a dynamic PBR point light in slot `0..3`."),
    "gl_tex_bind_normal": ("gl_tex_bind_normal(tex_id: i32, strength: f32) -> void", "Bind a tangent-space normal map to `GL_TEXTURE2` for cotangent TBN PBR shading (`0` to disable)."),
    "gl_tex_bind_roughness": ("gl_tex_bind_roughness(tex_id: i32) -> void", "Bind a roughness map to `GL_TEXTURE3` for PBR shading (`0` to disable)."),
    "gl_tex_gen_brick_normal": ("gl_tex_gen_brick_normal(size: i32) -> i32", "Procedurally generate a tiling brick normal map texture."),
    "gl_tex_gen_noise_roughness": ("gl_tex_gen_noise_roughness(size: i32, base: f32, variance: f32) -> i32", "Procedurally generate a tiling noise roughness map texture."),
    "gl_post_enable": ("gl_post_enable(bloom_threshold: f32, bloom_intensity: f32, vignette: f32) -> void", "Enable the offscreen FBO bloom + vignette post-processing pass."),
    "gl_post_disable": ("gl_post_disable() -> void", "Disable FBO post-processing and render directly to the backbuffer."),
    "gl_char_create": ("gl_char_create(x, y, z, radius, height: f32) -> i32", "Create a 3D capsule character controller with AABB wall sliding, 0.45m step-up, and terrain collision."),
    "gl_char_move": ("gl_char_move(id: i32, vx, vz, dt: f32) -> void", "Advance the capsule controller by `dt` seconds with horizontal velocity `(vx, vz)` and gravity."),
    "gl_char_jump": ("gl_char_jump(id: i32, impulse: f32) -> bool", "Apply an upward jump impulse if the capsule is grounded. Returns `true` if the jump fired."),
    "gl_char_add_aabb": ("gl_char_add_aabb(id: i32, min_x, min_y, min_z, max_x, max_y, max_z: f32) -> void", "Register an axis-aligned solid collider box for capsule sliding and step-up."),
    "gl_char_set_terrain": ("gl_char_set_terrain(id: i32, amp, freq, base_y: f32) -> void", "Attach a procedural heightfield terrain collider to the capsule controller."),
    "gl_gltf_load": ("gl_gltf_load(path: str) -> i32", "Load a `.gltf` (JSON + `.bin`/base64) or `.glb` binary 3D model with multi-node transforms and keyframe animations. Returns a handle `> 0` or `-1` on error."),
    "gl_gltf_draw": ("gl_gltf_draw(id: i32, x, y, z, sx, sy, sz, rx, ry, rz: f32, tint_rgb: i32) -> void", "Render a loaded glTF/GLB model at its rest pose."),
    "gl_gltf_draw_anim": ("gl_gltf_draw_anim(id: i32, time_sec: f32, x, y, z, sx, sy, sz, rx, ry, rz: f32, tint_rgb: i32) -> void", "Render a loaded glTF/GLB model evaluating looping keyframe `translation`/`rotation`/`scale` node animations at `time_sec`."),
    "gl_gltf_tris": ("gl_gltf_tris(id: i32) -> i32", "Return total triangle count across all primitives in a loaded glTF/GLB model."),
    "gl_gltf_nodes": ("gl_gltf_nodes(id: i32) -> i32", "Return the number of scene nodes in a loaded glTF/GLB model."),
    "gl_gltf_anim_duration": ("gl_gltf_anim_duration(id: i32) -> f32", "Return the animation clip duration in seconds for a loaded glTF/GLB model."),
    "gl_hud_begin": ("gl_hud_begin() -> void", "Enter 2D orthographic screen-space HUD rendering mode (top-left origin in pixels)."),
    "gl_hud_end": ("gl_hud_end() -> void", "Exit 2D HUD mode and restore 3D depth/projection state."),
    "gl_hud_anchor_x": ("gl_hud_anchor_x(anchor: i32, offset_x: f32) -> f32", "Compute screen X for a 9-point anchor (`0..8`: TL, TC, TR, ML, MC, MR, BL, BC, BR) plus pixel offset."),
    "gl_hud_anchor_y": ("gl_hud_anchor_y(anchor: i32, offset_y: f32) -> f32", "Compute screen Y for a 9-point anchor (`0..8`: TL, TC, TR, ML, MC, MR, BL, BC, BR) plus pixel offset."),
    "gl_hud_bar": ("gl_hud_bar(anchor: i32, ox, oy, w, h, ratio: f32, fill_rgb, bg_rgb, border_rgb: i32) -> void", "Draw an anchored progress/health bar clamped to `ratio` in `[0.0, 1.0]`."),
    "gl_hud_crosshair": ("gl_hud_crosshair(size, gap, thickness: f32, rgb: i32) -> void", "Draw a centered 4-prong reticle crosshair with center dot."),
    "gl_hud_minimap_begin": ("gl_hud_minimap_begin(anchor: i32, ox, oy, size: f32, px, pz, world_radius: f32, bg_rgb, border_rgb: i32) -> void", "Draw an anchored radar minimap centered on player `(px, pz)` covering `world_radius`."),
    "gl_hud_minimap_blip": ("gl_hud_minimap_blip(wx, wz, blip_size: f32, rgb: i32) -> void", "Plot a world-space `(wx, wz)` marker clamped inside the active minimap."),
    "gl_hud_text_anchored": ("gl_hud_text_anchored(anchor: i32, ox, oy: f32, text: str, scale: f32, rgb: i32) -> void", "Draw crisp scaled bitmap HUD text aligned automatically to the chosen 9-point anchor."),
    "read_file": ("read_file(path: str) -> str", "Read an entire UTF-8 text file into a string."),
    "write_file": ("write_file(path: str, content: str) -> bool", "Write a string to a file, creating or overwriting it."),
    "time_ms": ("time_ms() -> i64", "Return high-resolution monotonic timestamp in milliseconds."),
}


def _extract_doc_comments_by_line(text: str) -> Dict[int, str]:
    """Map 1-based declaration line numbers to their preceding `///` doc comment block."""
    docs: Dict[int, str] = {}
    buf: List[str] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if s.startswith("///"):
            buf.append(s[3:].strip())
        elif s == "" or s.startswith("@"):
            continue
        else:
            if buf:
                docs[lineno] = "\n".join(buf)
                buf = []
    return docs


def _find_official_packages_dir(start_dir: str = "") -> Optional[str]:
    """Locate the CADL official packages/ directory containing index.json."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = []
    if start_dir:
        candidates.append(os.path.join(start_dir, "packages"))
        candidates.append(os.path.join(os.path.dirname(start_dir), "packages"))
    env_home = os.environ.get("CADL_HOME", "")
    if env_home:
        candidates.append(os.path.join(env_home, "packages"))
    candidates.append(os.path.join(repo_root, "packages"))
    candidates.append(os.path.join(os.getcwd(), "packages"))
    for d in candidates:
        if os.path.isfile(os.path.join(d, "index.json")):
            return os.path.abspath(d)
    return None


def _resolve_local_module_path(target: str, base_dir: str) -> Optional[str]:
    """Best-effort resolution of a local module name or official CADL package (`cadl-http`, `cadl-input`)."""
    raw = target.strip().strip('"')
    cands = [raw]
    if not raw.endswith(".cadl"):
        cands.append(raw + ".cadl")
    for base in (base_dir, os.path.join(base_dir, "src")):
        for c in cands:
            p = os.path.abspath(os.path.join(base, c))
            if os.path.isfile(p):
                return p
    pkg_dir = _find_official_packages_dir(base_dir)
    if pkg_dir:
        lib_p = os.path.join(pkg_dir, raw, "src", "lib.cadl")
        if os.path.isfile(lib_p):
            return os.path.abspath(lib_p)
    return None


class CadlLspServer:
    def __init__(self):
        self.docs: Dict[str, str] = {}
        self.symbols: Dict[str, Dict[str, object]] = {}  # abs_path -> index dict
        self.pkg_meta: Dict[str, Dict[str, str]] = {}    # pkg_name -> metadata from packages/index.json
        self.pkg_symbols: Dict[str, Tuple[str, str, int, str, str]] = {}  # sym -> (pkg, sig, line, file, doc)
        self._packages_indexed = False
        self.running = True

    def _ensure_official_packages_indexed(self, base_dir: str = ""):
        if self._packages_indexed:
            return
        self._packages_indexed = True
        pkg_dir = _find_official_packages_dir(base_dir)
        if not pkg_dir:
            return
        idx_path = os.path.join(pkg_dir, "index.json")
        try:
            data = json.loads(open(idx_path, "r", encoding="utf-8").read())
            self.pkg_meta = data.get("packages", {})
        except Exception:
            self.pkg_meta = {}
        for pkg_name in sorted(self.pkg_meta.keys()):
            lib_p = os.path.join(pkg_dir, pkg_name, "src", "lib.cadl")
            if not os.path.isfile(lib_p):
                continue
            try:
                text = open(lib_p, "r", encoding="utf-8", errors="replace").read()
            except Exception:
                continue
            doc_map = _extract_doc_comments_by_line(text)
            for lineno, raw in enumerate(text.splitlines(), 1):
                m = re.match(r"^\s*pub\s+fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*(\([^)]*\)(?:\s*->\s*[A-Za-z0-9_<>,\s\[\]]+)?)", raw)
                if m:
                    fn_name = m.group(1)
                    sig = f"pub fn {fn_name}{m.group(2).strip()}"
                    doc = doc_map.get(lineno, self.pkg_meta.get(pkg_name, {}).get("description", ""))
                    self.pkg_symbols[fn_name] = (pkg_name, sig, lineno, os.path.abspath(lib_p), doc)

    def _parse_symbol_table(self, abs_path: str, text: str) -> Dict[str, object]:
        doc_map = _extract_doc_comments_by_line(text)
        sym_idx: Dict[str, object] = {
            "funcs": {},        # name -> (sig, line, file, is_pub, doc)
            "structs": {},      # name -> (StructDecl, line, file, is_pub, doc)
            "enums": {},        # name -> (EnumDecl, line, file, is_pub, doc)
            "traits": {},       # name -> (TraitDecl, line, file, is_pub, doc)
            "consts": {},       # name -> (sig, line, file, is_pub, doc)
            "type_aliases": {}, # name -> (sig, line, file, is_pub, doc)
            "impl_methods": {}, # type_name -> [(method_name, sig, line, file, is_pub, doc)]
            "externs": {},      # name -> (sig, line, file, is_pub, doc)
            "vars": {},         # var_name -> type_str
            "mod_aliases": {},  # alias -> abs_mod_path
            "from_imports": {}, # local_name -> (orig_name, abs_mod_path)
            "raw_imports": [],  # [abs_mod_path]
        }
        base_dir = os.path.dirname(os.path.abspath(abs_path)) if abs_path else os.getcwd()
        try:
            tokens = lex(text, abs_path)
            parser = Parser(tokens, abs_path)
            imports, enums, structs, externs, funcs, traits, impls = parser.parse_file()
            for imp in imports:
                if isinstance(imp, FromImportDecl):
                    mp = _resolve_local_module_path(imp.target, base_dir)
                    if mp:
                        for orig_name, local_alias in imp.items:
                            sym_idx["from_imports"][local_alias or orig_name] = (orig_name, mp)
                elif isinstance(imp, ImportDecl):
                    mp = _resolve_local_module_path(imp.target, base_dir)
                    if mp:
                        if getattr(imp, "namespaced", False):
                            alias = imp.alias or os.path.splitext(os.path.basename(imp.target))[0]
                            sym_idx["mod_aliases"][alias] = mp
                        else:
                            sym_idx["raw_imports"].append(mp)
            for c in getattr(parser, "consts", []):
                pub = getattr(c, "is_pub", False)
                pref = "pub " if pub else ""
                sym_idx["consts"][c.name] = (f"{pref}const {c.name}: {c.type_name}", c.line, abs_path, pub, doc_map.get(c.line, ""))
            for ta in getattr(parser, "type_aliases", []):
                pub = getattr(ta, "is_pub", False)
                pref = "pub " if pub else ""
                sym_idx["type_aliases"][ta.name] = (f"{pref}type {ta.name} = {ta.target_type}", ta.line, abs_path, pub, doc_map.get(ta.line, ""))
            for s in structs:
                pub = getattr(s, "is_pub", False)
                sym_idx["structs"][s.name] = (s, s.line, abs_path, pub, doc_map.get(s.line, ""))
            for e in enums:
                pub = getattr(e, "is_pub", False)
                sym_idx["enums"][e.name] = (e, e.line, abs_path, pub, doc_map.get(e.line, ""))
            for t in traits:
                pub = getattr(t, "is_pub", False)
                sym_idx["traits"][t.name] = (t, t.line, abs_path, pub, doc_map.get(t.line, ""))
            for ex in externs:
                ps = ", ".join(f"{p.name}: {p.type_name}" for p in ex.params)
                sym_idx["externs"][ex.name] = (f"extern fn {ex.name}({ps}) -> {ex.ret_type}", ex.line, abs_path, True, doc_map.get(ex.line, ""))
            for fn in funcs:
                pub = getattr(fn, "is_pub", False)
                pref = "pub " if pub else ""
                tp = f"<{', '.join(fn.type_params)}>" if getattr(fn, "type_params", None) else ""
                ps = ", ".join(f"{p.name}: {'mut ' if p.is_mut else ''}{'soa<' + p.type_name + '>' if p.is_soa else p.type_name}" for p in fn.params)
                sym_idx["funcs"][fn.name] = (f"{pref}fn {fn.name}{tp}({ps}) -> {fn.ret_type}", fn.line, abs_path, pub, doc_map.get(fn.line, ""))
            for im in impls:
                mlist = sym_idx["impl_methods"].setdefault(im.target_type, [])
                for m in im.methods:
                    pub = getattr(m, "is_pub", False)
                    pref = "pub " if pub else ""
                    ps = ", ".join(f"{p.name}: {p.type_name}" for p in m.params)
                    mlist.append((m.name, f"{pref}fn {im.target_type}::{m.name}({ps}) -> {m.ret_type}", m.line, abs_path, pub, doc_map.get(m.line, "")))
        except CadlError:
            pass

        # Best-effort local variable type scan (for dot-completion)
        for m in re.finditer(r"\blet\s+(?:mut\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z0-9_<>,\s\[\];\.]+?)\s*=", text):
            sym_idx["vars"][m.group(1)] = m.group(2).strip()
        for m in re.finditer(r"\blet\s+(?:mut\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(vec<[^>]+>|map<[^>]+>|pool<[^>]+>|soa<[^>]+>|chan<[^>]+>)", text):
            sym_idx["vars"][m.group(1)] = m.group(2).strip()
        for m in re.finditer(r"\blet\s+(?:mut\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*spawn\s*\(", text):
            sym_idx["vars"][m.group(1)] = "Task<T>"
        return sym_idx

    def _get_or_load_module_symbols(self, mod_path: str) -> Dict[str, object]:
        abs_mp = os.path.abspath(mod_path)
        uri = _path_to_uri(abs_mp)
        if uri in self.docs:
            return self._parse_symbol_table(abs_mp, self.docs[uri])
        if abs_mp in self.symbols:
            return self.symbols[abs_mp]
        if os.path.isfile(abs_mp):
            try:
                with open(abs_mp, "r", encoding="utf-8") as f:
                    mtext = f.read()
                msym = self._parse_symbol_table(abs_mp, mtext)
                self.symbols[abs_mp] = msym
                return msym
            except OSError:
                pass
        return {}

    def _index_document(self, abs_path: str, text: str) -> List[Dict[str, object]]:
        diags: List[Dict[str, object]] = []
        sym_idx = self._parse_symbol_table(abs_path, text)
        self.symbols[abs_path] = sym_idx

        # Pre-index imported local modules so hover/definition/completion are instant
        seen_mods = set()
        for mp in list(sym_idx["mod_aliases"].values()) + [p for _, p in sym_idx["from_imports"].values()] + list(sym_idx["raw_imports"]):
            if mp not in seen_mods and mp != abs_path:
                seen_mods.add(mp)
                self._get_or_load_module_symbols(mp)

        # Build source overrides from all currently open LSP documents
        overrides: Dict[str, str] = {}
        for d_uri, d_text in self.docs.items():
            overrides[_uri_to_path(d_uri)] = d_text
        overrides[abs_path] = text

        # Full semantic check for real-time diagnostics
        try:
            enums, structs, externs, funcs, traits, impls, _ = load_program(
                abs_path, source_overrides=overrides
            )
            TypeChecker(enums, structs, externs, funcs, traits, impls).check_program()
        except CadlError as err:
            err_file = os.path.abspath(err.filename) if err.filename else abs_path
            same_file = os.path.normcase(err_file) == os.path.normcase(os.path.abspath(abs_path))
            ln = max(0, (err.line or 1) - 1) if same_file else 0
            msg = err.message
            if not same_file and err.filename:
                msg = f"[{os.path.basename(err.filename)}:{err.line or 1}] {msg}"
            if err.hint:
                msg += f"\nhelp: {err.hint}"
            lines = text.splitlines()
            start_col = 0
            end_col = 1
            if ln < len(lines):
                line_s = lines[ln]
                if same_file and getattr(err, "col", 0) > 0:
                    start_col = max(0, err.col - 1)
                    end_col = max(start_col + 1, (err.end_col - 1) if getattr(err, "end_col", 0) > err.col else len(line_s))
                else:
                    start_col = len(line_s) - len(line_s.lstrip())
                    end_col = max(start_col + 1, len(line_s))
            diag_obj = {
                "range": {
                    "start": {"line": ln, "character": start_col},
                    "end": {"line": ln, "character": end_col},
                },
                "severity": 1,
                "source": "cadlc",
                "message": msg,
            }
            if getattr(err, "code", ""):
                diag_obj["code"] = err.code
            diags.append(diag_obj)
        return diags

    def _publish_diags(self, uri: str, text: str):
        abs_path = _uri_to_path(uri)
        diags = self._index_document(abs_path, text)
        _lsp_send({
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {"uri": uri, "diagnostics": diags},
        })

    def _format_symbol_hover(self, sym: Dict[str, object], name: str, only_pub: bool = False) -> Optional[str]:
        if name in sym.get("funcs", {}):
            sig, _, _, pub, doc = sym["funcs"][name]
            if only_pub and not pub:
                return None
            return f"```cadl\n{sig}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("structs", {}):
            sdecl, _, _, pub, doc = sym["structs"][name]
            if only_pub and not pub:
                return None
            pref = "pub " if pub else ""
            fs = "\n".join(f"    {fn}: {ft}," for fn, ft in sdecl.fields)
            return f"```cadl\n{pref}struct {sdecl.name} {{\n{fs}\n}}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("enums", {}):
            edecl, _, _, pub, doc = sym["enums"][name]
            if only_pub and not pub:
                return None
            pref = "pub " if pub else ""
            vs = ", ".join(edecl.variants)
            return f"```cadl\n{pref}enum {edecl.name} {{ {vs} }}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("traits", {}):
            tdecl, _, _, pub, doc = sym["traits"][name]
            if only_pub and not pub:
                return None
            pref = "pub " if pub else ""
            return f"```cadl\n{pref}trait {tdecl.name}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("consts", {}):
            sig, _, _, pub, doc = sym["consts"][name]
            if only_pub and not pub:
                return None
            return f"```cadl\n{sig}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("type_aliases", {}):
            sig, _, _, pub, doc = sym["type_aliases"][name]
            if only_pub and not pub:
                return None
            return f"```cadl\n{sig}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("externs", {}):
            sig, _, _, _, doc = sym["externs"][name]
            return f"```cadl\n{sig}\n```" + (f"\n\n{doc}" if doc else "")
        return None

    def _find_symbol_location(self, sym: Dict[str, object], name: str, only_pub: bool = False) -> Optional[Dict[str, object]]:
        for bucket in ("funcs", "structs", "enums", "traits", "consts", "type_aliases", "externs"):
            if name in sym.get(bucket, {}):
                entry = sym[bucket][name]
                ln, fp, pub = entry[1], entry[2], entry[3]
                if only_pub and not pub:
                    continue
                ln0 = max(0, (ln or 1) - 1)
                return {
                    "uri": _path_to_uri(fp),
                    "range": {"start": {"line": ln0, "character": 0}, "end": {"line": ln0, "character": len(name)}},
                }
        return None

    def _completions(self, uri: str, line_idx: int, col_idx: int) -> List[Dict[str, object]]:
        abs_path = _uri_to_path(uri)
        text = self.docs.get(uri, "")
        _, prefix = _word_at(text, line_idx, col_idx)
        sym = self.symbols.get(abs_path, {})
        items: List[Dict[str, object]] = []

        # Dot completion: module alias, struct fields, impl methods, vec/map/Option/Result/pool/chan/Task/array methods
        m_dot = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.[A-Za-z0-9_]*$", prefix)
        if m_dot:
            obj_name = m_dot.group(1)
            # 1. Namespaced module dot-completion (`mod.`)
            if obj_name in sym.get("mod_aliases", {}):
                msym = self._get_or_load_module_symbols(sym["mod_aliases"][obj_name])
                for fn_name, (sig, _, _, pub, doc) in msym.get("funcs", {}).items():
                    if pub:
                        items.append({"label": fn_name, "kind": 3, "detail": sig, "documentation": doc})
                for s_name, (_, _, _, pub, doc) in msym.get("structs", {}).items():
                    if pub:
                        items.append({"label": s_name, "kind": 22, "detail": f"pub struct {s_name}", "documentation": doc})
                for e_name, (_, _, _, pub, doc) in msym.get("enums", {}).items():
                    if pub:
                        items.append({"label": e_name, "kind": 13, "detail": f"pub enum {e_name}", "documentation": doc})
                for c_name, (sig, _, _, pub, doc) in msym.get("consts", {}).items():
                    if pub:
                        items.append({"label": c_name, "kind": 21, "detail": sig, "documentation": doc})
                for t_name, (sig, _, _, pub, doc) in msym.get("type_aliases", {}).items():
                    if pub:
                        items.append({"label": t_name, "kind": 25, "detail": sig, "documentation": doc})
                return items

            vt = sym.get("vars", {}).get(obj_name, "")
            if vt.startswith("chan<"):
                for mn, detail in (
                    ("send", "send(val: T) -> bool"),
                    ("recv", "recv() -> Option<T>"),
                    ("try_recv", "try_recv() -> Option<T>"),
                    ("close", "close() -> void"),
                ):
                    items.append({"label": mn, "kind": 2, "detail": detail})
                return items
            if vt.startswith("Task<"):
                items.append({"label": "join", "kind": 2, "detail": "join() -> T"})
                return items
            if vt.startswith("["):
                items.append({"label": "len", "kind": 5, "detail": "len: i32 (fixed array length)"})
                return items
            if vt.startswith("vec<") or not vt:
                for mn, detail in (
                    ("push", "push(val: T) -> void"),
                    ("pop", "pop() -> T"),
                    ("len", "len: i32"),
                    ("cap", "cap: i32"),
                    ("clear", "clear() -> void"),
                    ("free", "free() -> void"),
                    ("filter", "filter(|x| bool) -> vec<T>"),
                    ("map", "map(|x| U) -> vec<U>"),
                    ("par_map", "par_map(|x| U) -> vec<U> (parallel work-stealing)"),
                    ("any", "any(|x| bool) -> bool"),
                    ("all", "all(|x| bool) -> bool"),
                    ("find", "find(|x| bool) -> Option<T>"),
                    ("count", "count(|x| bool) -> i32"),
                    ("fold", "fold(init, |acc, x| acc) -> A"),
                    ("for_each", "for_each(|x| { ... }) -> void"),
                    ("sort_by", "sort_by(|a, b| bool) -> void"),
                ):
                    items.append({"label": mn, "kind": 2 if "(" in detail else 5, "detail": detail})
            if vt.startswith("Option<") or vt.startswith("Result<") or not vt:
                for mn, detail in (
                    ("is_some", "is_some() -> bool"),
                    ("is_none", "is_none() -> bool"),
                    ("is_ok", "is_ok() -> bool"),
                    ("is_err", "is_err() -> bool"),
                    ("unwrap", "unwrap() -> T"),
                    ("unwrap_or", "unwrap_or(default: T) -> T"),
                    ("unwrap_err", "unwrap_err() -> E"),
                ):
                    items.append({"label": mn, "kind": 2, "detail": detail})
            if vt.startswith("map<"):
                for mn, detail in (
                    ("set", "set(k, v) -> void"),
                    ("get", "get(k) -> V"),
                    ("has", "has(k) -> bool"),
                    ("del", "del(k) -> bool"),
                    ("len", "len: i32"),
                    ("clear", "clear() -> void"),
                    ("free", "free() -> void"),
                ):
                    items.append({"label": mn, "kind": 2 if "(" in detail else 5, "detail": detail})
            if vt.startswith("pool<"):
                for mn, detail in (
                    ("spawn", "spawn() -> handle<T>"),
                    ("despawn", "despawn(h: handle<T>) -> void"),
                    ("alive", "alive(h: handle<T>) -> bool"),
                ):
                    items.append({"label": mn, "kind": 2, "detail": detail})
            if vt in sym.get("structs", {}):
                sdecl = sym["structs"][vt][0]
                for fn_name, ft in sdecl.fields:
                    items.append({"label": fn_name, "kind": 5, "detail": f"{fn_name}: {ft}"})
            for mn, sig, _, _, _, doc in sym.get("impl_methods", {}).get(vt, []):
                items.append({"label": mn, "kind": 2, "detail": sig, "documentation": doc})
            return items

        # Namespace / Enum / Associated fn completion after `::`
        m_ns = re.search(r"([A-Za-z_][A-Za-z0-9_]*)::[A-Za-z0-9_]*$", prefix)
        if m_ns:
            ns = m_ns.group(1)
            if ns in sym.get("enums", {}):
                edecl = sym["enums"][ns][0]
                for v in edecl.variants:
                    items.append({"label": v, "kind": 20, "detail": f"{ns}::{v}"})
            for mn, sig, _, _, _, doc in sym.get("impl_methods", {}).get(ns, []):
                items.append({"label": mn, "kind": 3, "detail": sig, "documentation": doc})
            if ns in BUILTIN_PACKAGES:
                src_p = BUILTIN_PACKAGES[ns]["source"]
                for fm in re.finditer(r"^\s*(?:pub\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*\s*\([^)]*\)(?:\s*->\s*[^\s{]+)?)", src_p, re.M):
                    fname = fm.group(1).split("(")[0].strip()
                    items.append({"label": fname, "kind": 3, "detail": f"fn {ns}::{fm.group(1).strip()}"})
            if ns == "Option":
                items.append({"label": "Some", "kind": 20, "detail": "Option<T>::Some(val)"})
                items.append({"label": "None", "kind": 20, "detail": "Option<T>::None"})
            if ns == "Result":
                items.append({"label": "Ok", "kind": 20, "detail": "Result<T, E>::Ok(val)"})
                items.append({"label": "Err", "kind": 20, "detail": "Result<T, E>::Err(err)"})
            return items

        # General scope completion
        for kw in sorted(KEYWORDS | {"from", "spawn", "chan"}):
            items.append({"label": kw, "kind": 14, "detail": "keyword"})
        for ty in ("i32", "i64", "f32", "f64", "bool", "str", "ptr", "void", "Self", "Option", "Result", "Task"):
            items.append({"label": ty, "kind": 25, "detail": "type"})
        for ctor in ("Some", "None", "Ok", "Err"):
            items.append({"label": ctor, "kind": 20, "detail": "Option/Result constructor"})
        for alias, mp in sym.get("mod_aliases", {}).items():
            items.append({"label": alias, "kind": 9, "detail": f"module ({os.path.basename(mp)})"})
        for local_name, (orig_name, mp) in sym.get("from_imports", {}).items():
            items.append({"label": local_name, "kind": 3, "detail": f"imported from {os.path.basename(mp)} ({orig_name})"})
        for fn_name, (sig, _, _, _, doc) in sym.get("funcs", {}).items():
            items.append({"label": fn_name, "kind": 3, "detail": sig, "documentation": doc})
        for s_name, (_, _, _, _, doc) in sym.get("structs", {}).items():
            items.append({"label": s_name, "kind": 22, "detail": f"struct {s_name}", "documentation": doc})
        for e_name, (_, _, _, _, doc) in sym.get("enums", {}).items():
            items.append({"label": e_name, "kind": 13, "detail": f"enum {e_name}", "documentation": doc})
        for t_name, (_, _, _, _, doc) in sym.get("traits", {}).items():
            items.append({"label": t_name, "kind": 8, "detail": f"trait {t_name}", "documentation": doc})
        for c_name, (sig, _, _, _, doc) in sym.get("consts", {}).items():
            items.append({"label": c_name, "kind": 21, "detail": sig, "documentation": doc})
        for ta_name, (sig, _, _, _, doc) in sym.get("type_aliases", {}).items():
            items.append({"label": ta_name, "kind": 25, "detail": sig, "documentation": doc})
        for ex_name, (sig, _, _, _, doc) in sym.get("externs", {}).items():
            items.append({"label": ex_name, "kind": 3, "detail": sig, "documentation": doc})
        for bname, (ptypes, rt) in BUILTIN_SIGS.items():
            if bname in _LSP_BUILTIN_DOCS:
                bsig, bdoc = _LSP_BUILTIN_DOCS[bname]
                items.append({"label": bname, "kind": 3, "detail": bsig, "documentation": bdoc})
            else:
                ps = "..." if ptypes is None else ", ".join(ptypes)
                items.append({"label": bname, "kind": 3, "detail": f"builtin fn {bname}({ps}) -> {rt}"})
        for pname, pinfo in BUILTIN_PACKAGES.items():
            items.append({"label": pname, "kind": 9, "detail": f"std package v{pinfo['version']}"})
        self._ensure_official_packages_indexed(os.path.dirname(abs_path) if abs_path else "")
        seen_labels = {it["label"] for it in items}
        for pname, pmeta in self.pkg_meta.items():
            if pname not in seen_labels:
                items.append({
                    "label": pname,
                    "kind": 9,
                    "detail": f"official package v{pmeta.get('version', '1.0.0')}",
                    "documentation": pmeta.get("description", ""),
                })
                seen_labels.add(pname)
        for fn_name, (pname, sig, _, _, fdoc) in self.pkg_symbols.items():
            if fn_name not in seen_labels:
                items.append({
                    "label": fn_name,
                    "kind": 3,
                    "detail": f"[{pname}] {sig}",
                    "documentation": fdoc,
                })
                seen_labels.add(fn_name)
        return items

    def _hover(self, uri: str, line_idx: int, col_idx: int) -> Optional[Dict[str, object]]:
        abs_path = _uri_to_path(uri)
        text = self.docs.get(uri, "")
        word, prefix = _word_at(text, line_idx, col_idx)
        if not word:
            return None
        sym = self.symbols.get(abs_path, {})
        doc: Optional[str] = None

        # 1. Qualified module member `mod.item`
        m_mod = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.[A-Za-z0-9_]*$", prefix)
        if m_mod and m_mod.group(1) in sym.get("mod_aliases", {}):
            msym = self._get_or_load_module_symbols(sym["mod_aliases"][m_mod.group(1)])
            doc = self._format_symbol_hover(msym, word, only_pub=True)

        # 2. Associated method `Type::method`
        if not doc:
            m_assoc = re.search(r"([A-Za-z_][A-Za-z0-9_]*)::[A-Za-z0-9_]*$", prefix)
            if m_assoc:
                tname = m_assoc.group(1)
                for mn, sig, _, _, _, mdoc in sym.get("impl_methods", {}).get(tname, []):
                    if mn == word:
                        doc = f"```cadl\n{sig}\n```" + (f"\n\n{mdoc}" if mdoc else "")
                        break

        # 3. Same-file declarations (with `///` docs)
        if not doc:
            doc = self._format_symbol_hover(sym, word, only_pub=False)

        # 4. Imported module alias or `from mod import item`
        if not doc and word in sym.get("mod_aliases", {}):
            mp = sym["mod_aliases"][word]
            doc = f"```cadl\nimport {word}\n```\nLocal module `{os.path.basename(mp)}`"
        if not doc and word in sym.get("from_imports", {}):
            orig_name, mp = sym["from_imports"][word]
            msym = self._get_or_load_module_symbols(mp)
            doc = self._format_symbol_hover(msym, orig_name, only_pub=True)
            if doc:
                doc += f"\n\n*Imported from `{os.path.basename(mp)}`*"

        # 5. Local variables
        if not doc and word in sym.get("vars", {}):
            doc = f"```cadl\nlet {word}: {sym['vars'][word]}\n```"

        # 6. Rich builtin docs
        if not doc and word in _LSP_BUILTIN_DOCS:
            bsig, bdoc = _LSP_BUILTIN_DOCS[word]
            doc = f"```cadl\nbuiltin fn {bsig}\n```\n\n{bdoc}"
        elif not doc and word in BUILTIN_SIGS:
            ptypes, rt = BUILTIN_SIGS[word]
            ps = "..." if ptypes is None else ", ".join(ptypes)
            doc = f"```cadl\nbuiltin fn {word}({ps}) -> {rt}\n```"
        elif not doc and word in ("Option", "Some", "None"):
            doc = "```cadl\nenum Option<T> { Some(T), None }\n```\nBuilt-in optional type supporting `.is_some()`, `.is_none()`, `.unwrap()`, `.unwrap_or(def)`, `match`, and `?`."
        elif not doc and word in ("Result", "Ok", "Err"):
            doc = "```cadl\nenum Result<T, E> { Ok(T), Err(E) }\n```\nBuilt-in error type supporting `.is_ok()`, `.is_err()`, `.unwrap()`, `.unwrap_or(def)`, `.unwrap_err()`, `match`, and `defer`-safe `?`."
        elif not doc and word == "Task":
            doc = "```cadl\nTask<T>\n```\nTyped handle returned by `spawn(...)`. Call `.join()` to block until the worker finishes and retrieve `T`."

        # 7. Official CADL packages (all 26 packages in packages/)
        if not doc:
            self._ensure_official_packages_indexed(os.path.dirname(abs_path) if abs_path else "")
            if word in self.pkg_symbols:
                pname, sig, _, _, fdoc = self.pkg_symbols[word]
                doc = f"```cadl\n{sig}\n```\n\n*Official package `{pname}`*" + (f"\n\n{fdoc}" if fdoc else "")
            elif word in self.pkg_meta:
                pmeta = self.pkg_meta[word]
                doc = f"```cadl\nimport \"{word}\"\n```\n\n{pmeta.get('description', '')}"

        if not doc:
            return None
        return {"contents": {"kind": "markdown", "value": doc}}

    def _definition(self, uri: str, line_idx: int, col_idx: int) -> Optional[Dict[str, object]]:
        abs_path = _uri_to_path(uri)
        text = self.docs.get(uri, "")
        word, prefix = _word_at(text, line_idx, col_idx)
        if not word:
            return None
        sym = self.symbols.get(abs_path, {})

        # 1. Qualified `mod.item` -> jump directly to definition in `mod.cadl`
        m_mod = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.[A-Za-z0-9_]*$", prefix)
        if m_mod and m_mod.group(1) in sym.get("mod_aliases", {}):
            msym = self._get_or_load_module_symbols(sym["mod_aliases"][m_mod.group(1)])
            loc = self._find_symbol_location(msym, word, only_pub=True)
            if loc:
                return loc

        # 2. Associated method `Type::method`
        m_assoc = re.search(r"([A-Za-z_][A-Za-z0-9_]*)::[A-Za-z0-9_]*$", prefix)
        if m_assoc:
            for mn, _, ln, fp, _, _ in sym.get("impl_methods", {}).get(m_assoc.group(1), []):
                if mn == word:
                    ln0 = max(0, (ln or 1) - 1)
                    return {
                        "uri": _path_to_uri(fp),
                        "range": {"start": {"line": ln0, "character": 0}, "end": {"line": ln0, "character": len(word)}},
                    }

        # 3. Module alias itself -> jump to top of `mod.cadl`
        if word in sym.get("mod_aliases", {}):
            mp = sym["mod_aliases"][word]
            return {
                "uri": _path_to_uri(mp),
                "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 0}},
            }

        # 4. Same-file symbol
        loc = self._find_symbol_location(sym, word, only_pub=False)
        if loc:
            return loc

        # 5. Selective `from mod import a, b as c` -> jump to `orig_name` in `mod.cadl`
        if word in sym.get("from_imports", {}):
            orig_name, mp = sym["from_imports"][word]
            msym = self._get_or_load_module_symbols(mp)
            loc = self._find_symbol_location(msym, orig_name, only_pub=True)
            if loc:
                return loc

        # 6. Raw legacy `import "file.cadl"` fallback
        for mp in sym.get("raw_imports", []):
            msym = self._get_or_load_module_symbols(mp)
            loc = self._find_symbol_location(msym, word, only_pub=False)
            if loc:
                return loc

        # 7. Any impl method with matching name in current file
        for tname, mlist in sym.get("impl_methods", {}).items():
            for mn, _, ln, fp, _, _ in mlist:
                if mn == word:
                    ln0 = max(0, (ln or 1) - 1)
                    return {
                        "uri": _path_to_uri(fp),
                        "range": {"start": {"line": ln0, "character": 0}, "end": {"line": ln0, "character": len(word)}},
                    }

        # 8. Cross-file go-to-definition across all 26 official CADL packages
        self._ensure_official_packages_indexed(os.path.dirname(abs_path) if abs_path else "")
        if word in self.pkg_symbols:
            _, _, ln, fp, _ = self.pkg_symbols[word]
            ln0 = max(0, (ln or 1) - 1)
            return {
                "uri": _path_to_uri(fp),
                "range": {"start": {"line": ln0, "character": 0}, "end": {"line": ln0, "character": len(word)}},
            }
        return None

    def _document_symbols(self, uri: str) -> List[Dict[str, object]]:
        abs_path = _uri_to_path(uri)
        sym = self.symbols.get(abs_path, {})
        out: List[Dict[str, object]] = []
        def _mk(name: str, kind: int, ln: int, detail: str = "", children: Optional[List[Dict[str, object]]] = None):
            ln0 = max(0, (ln or 1) - 1)
            rng = {"start": {"line": ln0, "character": 0}, "end": {"line": ln0, "character": max(1, len(name))}}
            item: Dict[str, object] = {"name": name, "detail": detail, "kind": kind, "range": rng, "selectionRange": rng}
            if children:
                item["children"] = children
            return item
        for name, (sig, ln, _, _, _) in sym.get("consts", {}).items():
            out.append(_mk(name, 14, ln, sig))
        for name, (sig, ln, _, _, _) in sym.get("type_aliases", {}).items():
            out.append(_mk(name, 26, ln, sig))
        for name, (_, ln, _, _, _) in sym.get("structs", {}).items():
            kids = []
            for mn, sig, mln, _, _, _ in sym.get("impl_methods", {}).get(name, []):
                kids.append(_mk(mn, 6, mln, sig))
            out.append(_mk(name, 23, ln, f"struct {name}", kids or None))
        for name, (_, ln, _, _, _) in sym.get("enums", {}).items():
            out.append(_mk(name, 10, ln, f"enum {name}"))
        for name, (_, ln, _, _, _) in sym.get("traits", {}).items():
            out.append(_mk(name, 11, ln, f"trait {name}"))
        for name, (sig, ln, _, _, _) in sym.get("funcs", {}).items():
            out.append(_mk(name, 12, ln, sig))
        out.sort(key=lambda x: x["range"]["start"]["line"])
        return out

    def serve(self):
        # Ensure binary stdio on Windows so Content-Length framing is never corrupted by CRLF translation
        if os.name == "nt":
            try:
                import msvcrt
                msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
                msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
            except Exception:
                pass
        while self.running:
            msg = _lsp_read()
            if msg is None:
                break
            method = msg.get("method")
            msg_id = msg.get("id")
            params = msg.get("params") or {}

            if method == "initialize":
                _lsp_send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "capabilities": {
                            "textDocumentSync": 1,
                            "hoverProvider": True,
                            "definitionProvider": True,
                            "documentSymbolProvider": True,
                            "documentFormattingProvider": True,
                            "completionProvider": {"triggerCharacters": [".", ":"]},
                        },
                        "serverInfo": {"name": "cadlc-lsp", "version": "10.0.0"},
                    },
                })
            elif method == "initialized":
                pass
            elif method == "textDocument/didOpen":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                text = td.get("text", "")
                self.docs[uri] = text
                self._publish_diags(uri, text)
            elif method == "textDocument/didChange":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                changes = params.get("contentChanges", [])
                if changes:
                    text = changes[-1].get("text", "")
                    self.docs[uri] = text
                    self._publish_diags(uri, text)
            elif method == "textDocument/didSave":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                text = params.get("text")
                if text is None:
                    text = self.docs.get(uri, "")
                else:
                    self.docs[uri] = text
                self._publish_diags(uri, text)
            elif method == "textDocument/didClose":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                self.docs.pop(uri, None)
                _lsp_send({
                    "jsonrpc": "2.0",
                    "method": "textDocument/publishDiagnostics",
                    "params": {"uri": uri, "diagnostics": []},
                })
            elif method == "textDocument/completion":
                td = params.get("textDocument", {})
                pos = params.get("position", {})
                items = self._completions(td.get("uri", ""), pos.get("line", 0), pos.get("character", 0))
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": {"isIncomplete": False, "items": items}})
            elif method == "textDocument/hover":
                td = params.get("textDocument", {})
                pos = params.get("position", {})
                res = self._hover(td.get("uri", ""), pos.get("line", 0), pos.get("character", 0))
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": res})
            elif method == "textDocument/definition":
                td = params.get("textDocument", {})
                pos = params.get("position", {})
                res = self._definition(td.get("uri", ""), pos.get("line", 0), pos.get("character", 0))
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": res})
            elif method == "textDocument/documentSymbol":
                td = params.get("textDocument", {})
                res = self._document_symbols(td.get("uri", ""))
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": res})
            elif method == "textDocument/formatting":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                text = self.docs.get(uri, "")
                formatted = format_cadl_source(text)
                nlines = len(text.splitlines())
                _lsp_send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": [{
                        "range": {"start": {"line": 0, "character": 0}, "end": {"line": nlines + 1, "character": 0}},
                        "newText": formatted,
                    }],
                })
            elif method == "shutdown":
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": None})
            elif method == "exit":
                self.running = False
                break
            elif msg_id is not None:
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": None})


def cmd_lsp():
    CadlLspServer().serve()

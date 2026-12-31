"""CADL Native GCC/Clang, Incremental .o+PCH, Benchmark & WebAssembly Backends."""
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, Set, Tuple

from .ast import *
from .codegen_c import ALREADY_DECLARED_C, C_RUNTIME_HEADER, TYPE_MAP, CCodegen
from .errors import CadlError, _safe_relpath, format_error
from .loader import (
    _LAST_C_IMPORTS,
    _LAST_LOADED_CONSTS,
    _is_array_type,
    _is_tuple_type,
    _split_array_type,
    _split_tuple_types,
    load_program,
)
from .ownership import OwnershipChecker
from .project import _find_manifest, _parse_cadl_toml
from .typecheck import TypeChecker

def compile_native(
    c_code: str,
    out_bin: str,
    no_console: bool = False,
    use_openmp: bool = False,
    extra_libs: Optional[List[str]] = None,
    debug: bool = False,
    sanitize: bool = False,
) -> float:
    cc = shutil.which("gcc") or shutil.which("clang")
    if not cc:
        print("Error: gcc or clang is required to build native binaries.", file=sys.stderr)
        sys.exit(1)

    with tempfile.TemporaryDirectory(prefix="cadl_") as tmp:
        c_path = os.path.join(tmp, "out.c")
        with open(c_path, "w", encoding="utf-8") as f:
            f.write(c_code)

        if debug:
            flags = [cc, "-O0", "-g", "-std=c99", "-DCADL_DEBUG=1"]
        else:
            if os.name == "nt":
                flags = [cc, "-O3", "-mtune=native", "-mno-avx", "-std=c99"]
            else:
                flags = [cc, "-O3", "-march=native", "-std=c99"]
        if sanitize:
            flags.append("-fsanitize=address,undefined")
        if use_openmp:
            flags.append("-fopenmp")
        for inc_dir in _LAST_C_IMPORTS["include_dirs"]:
            flags.extend(["-I", inc_dir])
        flags.append(c_path)
        for c_src_file in _LAST_C_IMPORTS["c_sources"]:
            flags.append(c_src_file)
        flags += ["-o", out_bin]
        if os.name == "nt":
            flags += ["-mstackrealign", "-lgdi32", "-luser32", "-lwinmm", "-lws2_32", "-lwinhttp", "-lopengl32", "-ladvapi32", "-lm"]
            if no_console:
                flags.append("-mwindows")
        else:
            flags += ["-lm", "-pthread", "-ldl"]
        if extra_libs:
            flags.extend(extra_libs)
        for c_lib in _LAST_C_IMPORTS["link_libs"]:
            if c_lib not in flags:
                flags.append(c_lib)

        t0 = time.perf_counter()
        res = subprocess.run(flags, capture_output=True, text=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if res.returncode != 0:
            print("Internal C compiler error:\n", res.stderr, file=sys.stderr)
            sys.exit(1)
        return elapsed_ms


# =============================================================================
# Incremental Build Cache, Benchmark Runner & WebAssembly Backend
# =============================================================================

_CADL_CACHE_VERSION = "13.1.1"


def _get_cache_dir(entry_path: Optional[str] = None) -> str:
    mf = _find_manifest()
    if mf:
        base = os.path.dirname(os.path.abspath(mf))
    elif entry_path:
        base = os.path.dirname(os.path.abspath(entry_path))
    else:
        base = os.getcwd()
    return os.path.join(base, "target", "cache")


def _compute_build_hash(
    c_code: str,
    cc: str,
    no_console: bool,
    use_openmp: bool,
    extra_libs: Optional[List[str]],
    debug: bool,
    sanitize: bool,
    extra_tag: str = "",
) -> str:
    h = hashlib.sha256()
    h.update(_CADL_CACHE_VERSION.encode("utf-8"))
    h.update(b"\x00")
    h.update((cc or "").encode("utf-8"))
    h.update(b"\x00")
    h.update(os.name.encode("utf-8"))
    h.update(b"\x00")
    flags_sig = f"nc={int(no_console)}|omp={int(use_openmp)}|dbg={int(debug)}|san={int(sanitize)}|libs={','.join(extra_libs or [])}|tag={extra_tag}"
    h.update(flags_sig.encode("utf-8"))
    h.update(b"\x00")
    h.update(c_code.encode("utf-8"))
    for c_lib in _LAST_C_IMPORTS["link_libs"]:
        h.update(b"\x00lib:")
        h.update(c_lib.encode("utf-8"))
    for dep_f in list(_LAST_C_IMPORTS["header_files"]) + list(_LAST_C_IMPORTS["c_sources"]):
        h.update(b"\x00cdep:")
        h.update(dep_f.encode("utf-8"))
        if os.path.isfile(dep_f):
            with open(dep_f, "rb") as df:
                h.update(df.read())
    return h.hexdigest()



def _get_obj_cache_dir(entry_path: Optional[str] = None) -> str:
    d = os.path.join(_get_cache_dir(entry_path), "obj")
    os.makedirs(d, exist_ok=True)
    return d


def _ensure_runtime_pch(
    cc: str,
    obj_dir: str,
    compile_flags: List[str],
    debug: bool,
) -> Optional[Tuple[str, str]]:
    """Build or reuse a precompiled header (cadl_rt_<hash>.h.gch) for C_RUNTIME_HEADER.
    Returns (pch_dir, header_basename) or None if PCH generation fails.
    """
    h = hashlib.sha256()
    h.update(_CADL_CACHE_VERSION.encode("utf-8"))
    h.update(b"\x00")
    h.update(cc.encode("utf-8"))
    h.update(b"\x00")
    h.update("|".join(compile_flags).encode("utf-8"))
    h.update(b"\x00")
    h.update(b"dbg=1" if debug else b"dbg=0")
    h.update(b"\x00")
    h.update(C_RUNTIME_HEADER.encode("utf-8"))
    key = h.hexdigest()[:16]

    h_name = f"cadl_rt_{key}.h"
    h_path = os.path.join(obj_dir, h_name)
    gch_path = h_path + ".gch"
    if os.path.isfile(h_path) and os.path.isfile(gch_path) and os.path.getsize(gch_path) > 0:
        return (obj_dir, h_name)

    rt_src = ("#define CADL_DEBUG 1\n" if debug else "") + C_RUNTIME_HEADER + "\n"
    tmp_h = h_path + f".tmp.{os.getpid()}"
    with open(tmp_h, "w", encoding="utf-8") as f:
        f.write(rt_src)
    os.replace(tmp_h, h_path)

    tmp_gch = gch_path + f".tmp.{os.getpid()}"
    cmd = [cc] + compile_flags + ["-x", "c-header", h_path, "-o", tmp_gch]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        try:
            os.remove(tmp_gch)
        except OSError:
            pass
        return None
    os.replace(tmp_gch, gch_path)
    return (obj_dir, h_name)


def compile_incremental_cached(
    codegen: "CCodegen",
    c_code: str,
    stem: str,
    out_bin: Optional[str] = None,
    no_console: bool = False,
    use_openmp: bool = False,
    extra_libs: Optional[List[str]] = None,
    debug: bool = False,
    sanitize: bool = False,
    use_cache: bool = True,
    entry_path: Optional[str] = None,
    extra_tag: str = "",
    shared: bool = False,
) -> Tuple[str, float, bool, str, int, int]:
    """Compile C99 via per-module .o incremental object caching + precompiled runtime header.
    Returns (out_path, compile_ms, full_cache_hit, short_hash, obj_reused, obj_total).
    """
    cc = shutil.which("gcc") or shutil.which("clang")
    if not cc:
        print("Error: gcc or clang is required to build native binaries.", file=sys.stderr)
        sys.exit(1)

    tag_full = (extra_tag + "|shared=1") if shared else extra_tag
    digest = _compute_build_hash(
        c_code, cc, no_console, use_openmp, extra_libs, debug, sanitize, extra_tag=tag_full
    )
    short_hash = digest[:8]
    if shared:
        ext = ".dll" if os.name == "nt" else ".so"
    else:
        ext = ".exe" if os.name == "nt" else ""
    safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem or "cadl_app")

    cache_dir = _get_cache_dir(entry_path)
    os.makedirs(cache_dir, exist_ok=True)
    cached_bin = os.path.join(cache_dir, f"{safe_stem}_{digest[:16]}{ext}")

    if use_cache and os.path.isfile(cached_bin) and os.path.getsize(cached_bin) > 0:
        if out_bin and os.path.abspath(out_bin) != os.path.abspath(cached_bin):
            os.makedirs(os.path.dirname(os.path.abspath(out_bin)), exist_ok=True)
            tmp_out = out_bin + f".tmp.{os.getpid()}"
            shutil.copy2(cached_bin, tmp_out)
            os.replace(tmp_out, out_bin)
            return out_bin, 0.0, True, short_hash, 0, 0
        return cached_bin, 0.0, True, short_hash, 0, 0

    t0 = time.perf_counter()

    # Build base compiler flags (shared by PCH, module .o, and C source .o)
    if debug:
        c_flags = ["-O0", "-g", "-std=c99", "-DCADL_DEBUG=1"]
    else:
        if os.name == "nt":
            c_flags = ["-O3", "-mtune=native", "-mno-avx", "-std=c99"]
        else:
            c_flags = ["-O3", "-march=native", "-std=c99"]
    if os.name == "nt":
        c_flags.append("-mstackrealign")
    if sanitize:
        c_flags.append("-fsanitize=address,undefined")
    if use_openmp:
        c_flags.append("-fopenmp")
    if shared and os.name != "nt":
        c_flags.append("-fPIC")

    obj_dir = _get_obj_cache_dir(entry_path)
    pch_info = _ensure_runtime_pch(cc, obj_dir, c_flags, debug) if use_cache else None

    inc_flags: List[str] = []
    if pch_info:
        inc_flags.extend(["-I", pch_info[0]])
    for inc_dir in _LAST_C_IMPORTS["include_dirs"]:
        inc_flags.extend(["-I", inc_dir])

    # Hash C header dependencies once for imported .c source cache keys
    c_hdr_hasher = hashlib.sha256()
    for hf in _LAST_C_IMPORTS["header_files"]:
        c_hdr_hasher.update(hf.encode("utf-8"))
        if os.path.isfile(hf):
            with open(hf, "rb") as f_h:
                c_hdr_hasher.update(f_h.read())
    c_hdr_sig = c_hdr_hasher.hexdigest()[:16]

    # Prepare translation unit jobs: (obj_path, c_src_content_or_None, existing_c_path_or_None)
    flags_sig = "|".join(c_flags) + f"|cc={cc}|v={_CADL_CACHE_VERSION}"
    jobs: List[Tuple[str, Optional[str], Optional[str]]] = []

    if pch_info and getattr(codegen, "module_units", None):
        pch_inc = f'#include "{pch_info[1]}"\n'
        split_hdr = codegen.split_header
        for unit_name, unit_body in codegen.module_units:
            tu_src = pch_inc + split_hdr + "\n" + unit_body
            uh = hashlib.sha256((flags_sig + "\x00" + tu_src).encode("utf-8")).hexdigest()[:16]
            obj_p = os.path.join(obj_dir, f"{unit_name}_{uh}.o")
            jobs.append((obj_p, tu_src, None))
    else:
        uh = hashlib.sha256((flags_sig + "\x00" + c_code).encode("utf-8")).hexdigest()[:16]
        obj_p = os.path.join(obj_dir, f"mono_{uh}.o")
        jobs.append((obj_p, c_code, None))

    # Add imported C source files as individually cached .o units
    for c_src_f in _LAST_C_IMPORTS["c_sources"]:
        with open(c_src_f, "rb") as cf:
            c_bytes = cf.read()
        ch = hashlib.sha256((flags_sig + "\x00" + c_hdr_sig + "\x00" + c_src_f).encode("utf-8") + c_bytes).hexdigest()[:16]
        c_stem = re.sub(r"[^A-Za-z0-9_]+", "_", os.path.splitext(os.path.basename(c_src_f))[0])
        obj_p = os.path.join(obj_dir, f"csrc_{c_stem}_{ch}.o")
        jobs.append((obj_p, None, c_src_f))

    obj_total = len(jobs)
    obj_reused = 0
    to_compile: List[Tuple[str, Optional[str], Optional[str]]] = []
    obj_paths: List[str] = []

    for obj_p, tu_src, exist_c in jobs:
        obj_paths.append(obj_p)
        if use_cache and os.path.isfile(obj_p) and os.path.getsize(obj_p) > 0:
            obj_reused += 1
        else:
            to_compile.append((obj_p, tu_src, exist_c))

    # Compile only missing/changed .o units (in parallel when >1)
    if to_compile:
        with tempfile.TemporaryDirectory(prefix="cadl_obj_") as tmp_src_dir:
            def _compile_one(idx_item: Tuple[int, Tuple[str, Optional[str], Optional[str]]]) -> Optional[str]:
                idx, (obj_p, tu_src, exist_c) = idx_item
                if exist_c is not None:
                    src_file = exist_c
                else:
                    src_file = os.path.join(tmp_src_dir, f"u_{idx}.c")
                    with open(src_file, "w", encoding="utf-8") as sf:
                        sf.write(tu_src or "")
                tmp_o = obj_p + f".tmp.{os.getpid()}.{idx}"
                cmd = [cc] + c_flags + inc_flags + ["-c", src_file, "-o", tmp_o]
                res = subprocess.run(cmd, capture_output=True, text=True)
                if res.returncode != 0:
                    try:
                        os.remove(tmp_o)
                    except OSError:
                        pass
                    return res.stderr
                os.replace(tmp_o, obj_p)
                return None

            if len(to_compile) == 1:
                err = _compile_one((0, to_compile[0]))
                if err is not None:
                    print("Internal C compiler error:\n", err, file=sys.stderr)
                    sys.exit(1)
            else:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=min(len(to_compile), os.cpu_count() or 4)) as ex:
                    for err in ex.map(_compile_one, enumerate(to_compile)):
                        if err is not None:
                            print("Internal C compiler error:\n", err, file=sys.stderr)
                            sys.exit(1)

    # Link all .o units into target binary or shared library atomically
    target_bin = cached_bin if use_cache else (out_bin or cached_bin)
    os.makedirs(os.path.dirname(os.path.abspath(target_bin)), exist_ok=True)
    tmp_link = target_bin + f".tmp.{os.getpid()}"
    link_cmd = [cc]
    if shared:
        link_cmd.append("-shared")
    if sanitize:
        link_cmd.append("-fsanitize=address,undefined")
    if use_openmp:
        link_cmd.append("-fopenmp")
    link_cmd.extend(obj_paths)
    link_cmd.extend(["-o", tmp_link])
    if os.name == "nt":
        link_cmd += ["-mstackrealign", "-lgdi32", "-luser32", "-lwinmm", "-lws2_32", "-lwinhttp", "-lopengl32", "-ladvapi32", "-lm"]
        if no_console and not shared:
            link_cmd.append("-mwindows")
    else:
        link_cmd += ["-lm", "-pthread", "-ldl"]
    if extra_libs:
        link_cmd.extend(extra_libs)
    for c_lib in _LAST_C_IMPORTS["link_libs"]:
        if c_lib not in link_cmd:
            link_cmd.append(c_lib)

    res_l = subprocess.run(link_cmd, capture_output=True, text=True)
    if res_l.returncode != 0:
        try:
            os.remove(tmp_link)
        except OSError:
            pass
        print("Internal C linker error:\n", res_l.stderr, file=sys.stderr)
        sys.exit(1)
    os.replace(tmp_link, target_bin)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    if out_bin and os.path.abspath(out_bin) != os.path.abspath(target_bin):
        os.makedirs(os.path.dirname(os.path.abspath(out_bin)), exist_ok=True)
        tmp_cp = out_bin + f".tmp.{os.getpid()}"
        shutil.copy2(target_bin, tmp_cp)
        os.replace(tmp_cp, out_bin)
        return out_bin, elapsed_ms, False, short_hash, obj_reused, obj_total

    return target_bin, elapsed_ms, False, short_hash, obj_reused, obj_total


def compile_native_cached(
    c_code: str,
    stem: str,
    out_bin: Optional[str] = None,
    no_console: bool = False,
    use_openmp: bool = False,
    extra_libs: Optional[List[str]] = None,
    debug: bool = False,
    sanitize: bool = False,
    use_cache: bool = True,
    entry_path: Optional[str] = None,
    extra_tag: str = "",
) -> Tuple[str, float, bool, str]:
    """Compile C99 to native binary using target/cache/ content-addressed caching.
    Returns (bin_path, compile_ms, cache_hit, short_hash).
    """
    cc = shutil.which("gcc") or shutil.which("clang")
    if not cc:
        print("Error: gcc or clang is required to build native binaries.", file=sys.stderr)
        sys.exit(1)

    digest = _compute_build_hash(
        c_code, cc, no_console, use_openmp, extra_libs, debug, sanitize, extra_tag=extra_tag
    )
    short_hash = digest[:8]
    ext = ".exe" if os.name == "nt" else ""
    safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem or "cadl_app")

    if not use_cache:
        if not out_bin:
            raise RuntimeError("out_bin required when use_cache=False")
        ms = compile_native(
            c_code, out_bin, no_console=no_console, use_openmp=use_openmp,
            extra_libs=extra_libs, debug=debug, sanitize=sanitize,
        )
        return out_bin, ms, False, short_hash

    cache_dir = _get_cache_dir(entry_path)
    os.makedirs(cache_dir, exist_ok=True)
    cached_bin = os.path.join(cache_dir, f"{safe_stem}_{digest[:16]}{ext}")

    if os.path.isfile(cached_bin) and os.path.getsize(cached_bin) > 0:
        if out_bin and os.path.abspath(out_bin) != os.path.abspath(cached_bin):
            os.makedirs(os.path.dirname(os.path.abspath(out_bin)), exist_ok=True)
            shutil.copy2(cached_bin, out_bin)
            return out_bin, 0.0, True, short_hash
        return cached_bin, 0.0, True, short_hash

    ms = compile_native(
        c_code, cached_bin, no_console=no_console, use_openmp=use_openmp,
        extra_libs=extra_libs, debug=debug, sanitize=sanitize,
    )

    # Update lightweight cache metadata index
    idx_path = os.path.join(cache_dir, "cache_index.json")
    try:
        idx = {}
        if os.path.isfile(idx_path):
            with open(idx_path, "r", encoding="utf-8") as jf:
                idx = json.load(jf)
        idx[digest[:16]] = {
            "stem": safe_stem,
            "entry": entry_path or "",
            "debug": debug,
            "sanitize": sanitize,
            "size_bytes": os.path.getsize(cached_bin),
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        with open(idx_path, "w", encoding="utf-8") as jf:
            json.dump(idx, jf, indent=2)
    except Exception:
        pass

    if out_bin and os.path.abspath(out_bin) != os.path.abspath(cached_bin):
        os.makedirs(os.path.dirname(os.path.abspath(out_bin)), exist_ok=True)
        shutil.copy2(cached_bin, out_bin)
        return out_bin, ms, False, short_hash

    return cached_bin, ms, False, short_hash


def cmd_clean():
    cache_dir = _get_cache_dir()
    if not os.path.isdir(cache_dir):
        print(f"[cadlc] Cache already clean ({cache_dir} does not exist).")
        return
    file_count = 0
    total_bytes = 0
    for root, _, files in os.walk(cache_dir):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                total_bytes += os.path.getsize(fp)
                file_count += 1
            except OSError:
                pass
    shutil.rmtree(cache_dir, ignore_errors=True)
    if total_bytes >= 1024 * 1024:
        size_str = f"{total_bytes / (1024.0 * 1024.0):.2f} MB"
    else:
        size_str = f"{total_bytes / 1024.0:.1f} KB"
    print(f"[cadlc] Cleaned {file_count} cached file(s) ({size_str}) from {cache_dir}")


# Micro-Benchmark Runner

_CADL_BENCH_HARNESS_C = r'''
#include <math.h>
#ifdef _WIN32
#include <windows.h>
static double _cadl_bench_now_ns(void) {
    static LARGE_INTEGER freq = {0};
    if (freq.QuadPart == 0) QueryPerformanceFrequency(&freq);
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    return ((double)now.QuadPart * 1e9) / (double)freq.QuadPart;
}
#else
#include <time.h>
static double _cadl_bench_now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e9 + (double)ts.tv_nsec;
}
#endif

static volatile int64_t _cadl_bench_sink = 0;

typedef void (*_cadl_bench_fn)(void);
typedef struct {
    const char *name;
    _cadl_bench_fn fn;
} _CadlBenchEntry;

static int _cadl_cmp_dbl(const void *a, const void *b) {
    double da = *(const double *)a, db = *(const double *)b;
    return (da < db) ? -1 : (da > db ? 1 : 0);
}

static void _cadl_fmt_ns(double ns, char *buf, size_t sz) {
    if (ns < 1000.0) snprintf(buf, sz, "%7.1f ns", ns);
    else if (ns < 1e6) snprintf(buf, sz, "%7.2f us", ns / 1e3);
    else if (ns < 1e9) snprintf(buf, sz, "%7.2f ms", ns / 1e6);
    else snprintf(buf, sz, "%7.3f s ", ns / 1e9);
}

static void _cadl_fmt_ops(double ops, char *buf, size_t sz) {
    if (ops >= 1e9) snprintf(buf, sz, "%7.2f Gops/s", ops / 1e9);
    else if (ops >= 1e6) snprintf(buf, sz, "%7.2f Mops/s", ops / 1e6);
    else if (ops >= 1e3) snprintf(buf, sz, "%7.2f Kops/s", ops / 1e3);
    else snprintf(buf, sz, "%7.1f ops/s ", ops);
}
'''


def _discover_bench_files(target: Optional[str]) -> List[str]:
    if target:
        if os.path.isfile(target):
            return [target]
        if os.path.isdir(target):
            found = []
            for root, dirs, files in os.walk(target):
                dirs[:] = [d for d in dirs if d not in ("target", ".git", "cadl_packages")]
                for fn in sorted(files):
                    if fn.endswith(".cadl") and ("bench" in fn.lower()):
                        found.append(os.path.join(root, fn))
            return found
        print(f"Error: benchmark path not found: {target}", file=sys.stderr)
        sys.exit(1)

    found = []
    if os.path.isdir("benches"):
        for fn in sorted(os.listdir("benches")):
            if fn.endswith(".cadl"):
                found.append(os.path.join("benches", fn))
    if not found:
        for fn in sorted(os.listdir(".")):
            if fn.endswith(".cadl") and fn.startswith("bench_"):
                found.append(fn)
    if not found:
        mf = _find_manifest()
        if mf:
            cfg = _parse_cadl_toml(mf)
            entry = cfg.get("package", {}).get("entry", "src/main.cadl")
            if os.path.isfile(entry):
                found.append(entry)
    return found


def cmd_bench(args: List[str]):
    target: Optional[str] = None
    flt: Optional[str] = None
    samples = 5
    target_ms = 120
    fixed_iters = 0
    json_out: Optional[str] = None
    debug_mode = False
    use_cache = True

    i = 0
    while i < len(args):
        a = args[i]
        if a == "--filter" and i + 1 < len(args):
            flt = args[i + 1]
            i += 2
        elif a == "--samples" and i + 1 < len(args):
            samples = max(1, int(args[i + 1]))
            i += 2
        elif a == "--time" and i + 1 < len(args):
            target_ms = max(10, int(args[i + 1]))
            i += 2
        elif a == "--iters" and i + 1 < len(args):
            fixed_iters = max(1, int(args[i + 1]))
            i += 2
        elif a == "--json" and i + 1 < len(args):
            json_out = args[i + 1]
            i += 2
        elif a == "--debug":
            debug_mode = True
            i += 1
        elif a == "--no-cache":
            use_cache = False
            i += 1
        elif not a.startswith("-") and target is None:
            target = a
            i += 1
        else:
            print(f"Unknown bench option: {a}", file=sys.stderr)
            sys.exit(1)

    files = _discover_bench_files(target)
    if not files:
        print("Error: no benchmark .cadl files found (pass a file, or create bench_*.cadl / benches/*.cadl).", file=sys.stderr)
        sys.exit(1)

    all_json_records = []
    total_benches = 0

    for fp in files:
        source_map: Dict[str, List[str]] = {}
        t0 = time.perf_counter()
        try:
            enums, structs, externs, funcs, traits, impls, source_map = load_program(fp)
            TypeChecker(enums, structs, externs, funcs, traits, impls).check_program()
            bench_fns = [
                fn for fn in funcs
                if fn.name.startswith("bench_") and len(fn.params) == 0 and not fn.type_params
                and (flt is None or flt in fn.name)
            ]
            if not bench_fns:
                continue

            codegen = CCodegen(enums, structs, externs, funcs, traits, impls, debug=debug_mode)
            c_code = codegen.generate()
            uses_openmp = codegen.uses_openmp
        except CadlError as err:
            print(format_error(err, source_map), file=sys.stderr)
            sys.exit(1)
        fe_ms = (time.perf_counter() - t0) * 1000.0

        # Rename original main() if present so our benchmark harness owns main()
        c_code = re.sub(r"\bint\s+main\s*\(", "static int _cadl_user_orig_main(", c_code, count=1)

        # Build wrapper thunks (handling both void and non-void bench_* returns safely)
        thunk_lines = []
        entry_lines = []
        for bfn in bench_fns:
            if bfn.ret_type == "void":
                thunk_lines.append(
                    f"static void _cadl_bthunk_{bfn.name}(void) {{ {bfn.name}(); __asm__ __volatile__(\"\" ::: \"memory\"); }}"
                )
            elif bfn.ret_type in ("i32", "i64", "bool", "u8", "u32", "u64"):
                thunk_lines.append(
                    f"static void _cadl_bthunk_{bfn.name}(void) {{ _cadl_bench_sink ^= (int64_t){bfn.name}(); }}"
                )
            elif bfn.ret_type in ("f32", "f64"):
                thunk_lines.append(
                    f"static void _cadl_bthunk_{bfn.name}(void) {{ double _r = (double){bfn.name}(); _cadl_bench_sink ^= (int64_t)(_r * 1000.0); }}"
                )
            else:
                thunk_lines.append(
                    f"static void _cadl_bthunk_{bfn.name}(void) {{ (void){bfn.name}(); __asm__ __volatile__(\"\" ::: \"memory\"); }}"
                )
            entry_lines.append(f'    {{"{bfn.name}", _cadl_bthunk_{bfn.name}}},')

        harness_main = (
            _CADL_BENCH_HARNESS_C
            + "\n".join(thunk_lines)
            + "\n\nint main(void) {\n"
            + f"    const int SAMPLES = {samples};\n"
            + f"    const double TARGET_NS = {(target_ms * 1e6):.1f};\n"
            + f"    const int64_t FIXED_ITERS = {fixed_iters};\n"
            + "    _CadlBenchEntry entries[] = {\n"
            + "\n".join(entry_lines)
            + "\n    };\n"
            + "    int n_entries = (int)(sizeof(entries) / sizeof(entries[0]));\n"
            + "    printf(\"%-28s %10s %10s %10s %10s %14s %10s\\n\", \"Benchmark\", \"Median\", \"Min\", \"Mean\", \"StdDev\", \"Throughput\", \"Iters\");\n"
            + "    printf(\"--------------------------------------------------------------------------------------------------\\n\");\n"
            + "    for (int i = 0; i < n_entries; i++) {\n"
            + "        _cadl_bench_fn fn = entries[i].fn;\n"
            + "        /* Warmup (~10 ms or at least 2 calls) */\n"
            + "        double w0 = _cadl_bench_now_ns();\n"
            + "        int64_t w_cnt = 0;\n"
            + "        do { fn(); w_cnt++; } while ((_cadl_bench_now_ns() - w0) < 1e7 && w_cnt < 100000);\n"
            + "        double w_el = _cadl_bench_now_ns() - w0;\n"
            + "        double est_ns = (w_el > 1.0) ? (w_el / (double)w_cnt) : 1.0;\n"
            + "        int64_t iters = FIXED_ITERS;\n"
            + "        if (iters <= 0) {\n"
            + "            iters = (int64_t)(TARGET_NS / est_ns);\n"
            + "            if (iters < 1) iters = 1;\n"
            + "            if (iters > 50000000) iters = 50000000;\n"
            + "        }\n"
            + "        double vals[64];\n"
            + "        int sc = (SAMPLES > 64) ? 64 : SAMPLES;\n"
            + "        for (int s = 0; s < sc; s++) {\n"
            + "            double t0 = _cadl_bench_now_ns();\n"
            + "            for (int64_t k = 0; k < iters; k++) fn();\n"
            + "            double dt = _cadl_bench_now_ns() - t0;\n"
            + "            vals[s] = dt / (double)iters;\n"
            + "        }\n"
            + "        double sum = 0.0;\n"
            + "        for (int s = 0; s < sc; s++) sum += vals[s];\n"
            + "        double mean = sum / (double)sc;\n"
            + "        double var = 0.0;\n"
            + "        for (int s = 0; s < sc; s++) { double d = vals[s] - mean; var += d * d; }\n"
            + "        double stddev = sqrt(var / (double)sc);\n"
            + "        qsort(vals, (size_t)sc, sizeof(double), _cadl_cmp_dbl);\n"
            + "        double median = vals[sc / 2];\n"
            + "        double vmin = vals[0];\n"
            + "        double ops = (median > 1e-9) ? (1e9 / median) : 0.0;\n"
            + "        char b_med[32], b_min[32], b_mean[32], b_sd[32], b_ops[32];\n"
            + "        _cadl_fmt_ns(median, b_med, sizeof(b_med));\n"
            + "        _cadl_fmt_ns(vmin, b_min, sizeof(b_min));\n"
            + "        _cadl_fmt_ns(mean, b_mean, sizeof(b_mean));\n"
            + "        _cadl_fmt_ns(stddev, b_sd, sizeof(b_sd));\n"
            + "        _cadl_fmt_ops(ops, b_ops, sizeof(b_ops));\n"
            + "        printf(\"%-28s %10s %10s %10s %10s %14s %10lld\\n\", entries[i].name, b_med, b_min, b_mean, b_sd, b_ops, (long long)iters);\n"
            + "        fprintf(stderr, \"__CADL_BENCH_JSON__ %s %.4f %.4f %.4f %.4f %.2f %lld\\n\", entries[i].name, median, vmin, mean, stddev, ops, (long long)iters);\n"
            + "    }\n"
            + "    return 0;\n"
            + "}\n"
        )

        full_c = c_code + "\n" + harness_main
        stem = f"bench_{os.path.splitext(os.path.basename(fp))[0]}"

        if use_cache:
            bin_path, cc_ms, hit, shash = compile_native_cached(
                full_c, stem, use_openmp=uses_openmp, debug=debug_mode,
                use_cache=True, entry_path=fp, extra_tag=f"bench_s{samples}_t{target_ms}_i{fixed_iters}",
            )
            cache_note = f"cache hit ({shash}) 0.0 ms" if hit else f"native build in {cc_ms:.1f} ms (cached {shash})"
            print(f"[cadlc bench] {fp} ({len(bench_fns)} benchmark(s)) | check {fe_ms:.2f} ms | {cache_note}", flush=True)
            proc = subprocess.run([bin_path], capture_output=True, text=True)
        else:
            with tempfile.TemporaryDirectory(prefix="cadl_bench_") as tmp:
                bin_path = os.path.join(tmp, "bench_bin.exe" if os.name == "nt" else "bench_bin")
                cc_ms = compile_native(full_c, bin_path, use_openmp=uses_openmp, debug=debug_mode)
                print(f"[cadlc bench] {fp} ({len(bench_fns)} benchmark(s)) | check {fe_ms:.2f} ms | native build in {cc_ms:.1f} ms", flush=True)
                proc = subprocess.run([bin_path], capture_output=True, text=True)

        if proc.stdout:
            print(proc.stdout, end="")
        if proc.returncode != 0:
            if proc.stderr:
                print(proc.stderr, file=sys.stderr)
            sys.exit(proc.returncode)

        for line in (proc.stderr or "").splitlines():
            if line.startswith("__CADL_BENCH_JSON__ "):
                parts = line.split()
                if len(parts) == 8:
                    all_json_records.append({
                        "file": fp,
                        "name": parts[1],
                        "median_ns": float(parts[2]),
                        "min_ns": float(parts[3]),
                        "mean_ns": float(parts[4]),
                        "stddev_ns": float(parts[5]),
                        "ops_per_sec": float(parts[6]),
                        "iters": int(parts[7]),
                    })
                    total_benches += 1

    if total_benches == 0:
        print("[cadlc bench] No matching `fn bench_*()` functions found.")
        return

    if json_out:
        payload = {
            "cadl_version": _CADL_CACHE_VERSION,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "samples": samples,
            "target_ms": target_ms,
            "benchmarks": all_json_records,
        }
        with open(json_out, "w", encoding="utf-8") as jf:
            json.dump(payload, jf, indent=2)
        print(f"[cadlc bench] Wrote JSON report to {json_out}")


# WebAssembly 1.0 Backend

class _WasmFallbackNeeded(Exception):
    """Raised when a CADL program uses full-runtime C features outside the pure-WASM subset."""
    pass


def _uleb128(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val != 0:
            b |= 0x80
        out.append(b)
        if val == 0:
            break
    return bytes(out)


def _sleb128(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if (val == 0 and (b & 0x40) == 0) or (val == -1 and (b & 0x40) != 0):
            out.append(b)
            break
        out.append(b | 0x80)
    return bytes(out)


def _wasm_vec(items: List[bytes]) -> bytes:
    return _uleb128(len(items)) + b"".join(items)


def _wasm_section(sec_id: int, payload: bytes) -> bytes:
    return bytes([sec_id]) + _uleb128(len(payload)) + payload


def _wasm_str(s: str) -> bytes:
    raw = s.encode("utf-8")
    return _uleb128(len(raw)) + raw


class WasmEmitter:
    """WebAssembly 1.0 binary emitter for CADL functions."""

    TYPE_MAP = {
        "i32": 0x7F,
        "bool": 0x7F,
        "i64": 0x7E,
        "f32": 0x7D,
        "f64": 0x7C,
    }

    def __init__(self, funcs: List[FnDecl]):
        self.funcs = [f for f in funcs if not f.type_params]
        self.func_sigs: Dict[str, Tuple[List[str], str]] = {}
        self.func_idx: Dict[str, int] = {}
        self.type_list: List[Tuple[Tuple[int, ...], Tuple[int, ...]]] = []
        self.type_map: Dict[Tuple[Tuple[int, ...], Tuple[int, ...]], int] = {}
        self.data_segments: List[Tuple[int, bytes]] = []
        self.str_pool: Dict[str, Tuple[int, int]] = {}
        self.next_data_addr = 1024

        # Built-in JS host imports (indices 0..5)
        self.imports = [
            ("env", "print_i32", (0x7F,), ()),
            ("env", "print_i64", (0x7E,), ()),
            ("env", "print_f32", (0x7D,), ()),
            ("env", "print_f64", (0x7C,), ()),
            ("env", "print_str", (0x7F, 0x7F), ()),
            ("env", "print_nl", (), ()),
        ]
        self.import_idx = {name: idx for idx, (_, name, _, _) in enumerate(self.imports)}

    def _intern_type(self, params: Tuple[int, ...], results: Tuple[int, ...]) -> int:
        key = (params, results)
        if key not in self.type_map:
            self.type_map[key] = len(self.type_list)
            self.type_list.append(key)
        return self.type_map[key]

    def _intern_str(self, text: str) -> Tuple[int, int]:
        if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
            text = text[1:-1].replace('\\"', '"').replace('\\n', '\n').replace('\\t', '\t').replace('\\\\', '\\')
        if text in self.str_pool:
            return self.str_pool[text]
        raw = text.encode("utf-8")
        addr = self.next_data_addr
        self.next_data_addr += len(raw) + 1
        self.data_segments.append((addr, raw))
        self.str_pool[text] = (addr, len(raw))
        return addr, len(raw)

    def _wtype(self, cadl_ty: str) -> int:
        if cadl_ty not in self.TYPE_MAP:
            raise _WasmFallbackNeeded(f"Type '{cadl_ty}' requires full C/Emscripten WASM runtime")
        return self.TYPE_MAP[cadl_ty]

    def emit(self) -> Tuple[bytes, List[Dict[str, object]]]:
        import struct as _struct

        # 1. Register import types
        import_entries = []
        for mod, name, p_tys, r_tys in self.imports:
            tidx = self._intern_type(p_tys, r_tys)
            import_entries.append(_wasm_str(mod) + _wasm_str(name) + b"\x00" + _uleb128(tidx))

        # 2. Register CADL function signatures
        base_idx = len(self.imports)
        fn_type_indices = []
        exported_meta = []
        for idx, fn in enumerate(self.funcs):
            p_cadl = [p.type_name for p in fn.params]
            p_wasm = tuple(self._wtype(t) for t in p_cadl)
            r_wasm = () if fn.ret_type == "void" else (self._wtype(fn.ret_type),)
            tidx = self._intern_type(p_wasm, r_wasm)
            fn_type_indices.append(_uleb128(tidx))
            self.func_sigs[fn.name] = (p_cadl, fn.ret_type)
            self.func_idx[fn.name] = base_idx + idx
            exported_meta.append({
                "name": fn.name,
                "params": [{"name": p.name, "type": p.type_name} for p in fn.params],
                "ret": fn.ret_type,
            })

        # 3. Compile each CADL function body
        code_bodies = []
        for fn in self.funcs:
            code_bodies.append(self._emit_func(fn, _struct))

        # 4. Assemble sections
        type_entries = []
        for p_tys, r_tys in self.type_list:
            type_entries.append(
                b"\x60" + _uleb128(len(p_tys)) + bytes(p_tys)
                + _uleb128(len(r_tys)) + bytes(r_tys)
            )
        sec_type = _wasm_section(1, _wasm_vec(type_entries))
        sec_import = _wasm_section(2, _wasm_vec(import_entries))
        sec_func = _wasm_section(3, _wasm_vec(fn_type_indices))
        # Memory: 1 page (64 KB) initial
        sec_mem = _wasm_section(5, _wasm_vec([b"\x00" + _uleb128(1)]))

        export_entries = [_wasm_str("memory") + b"\x02" + _uleb128(0)]
        for fn in self.funcs:
            export_entries.append(_wasm_str(fn.name) + b"\x00" + _uleb128(self.func_idx[fn.name]))
        sec_export = _wasm_section(7, _wasm_vec(export_entries))
        sec_code = _wasm_section(10, _wasm_vec(code_bodies))

        sections = [sec_type, sec_import, sec_func, sec_mem, sec_export, sec_code]
        if self.data_segments:
            data_entries = []
            for addr, raw in self.data_segments:
                # Active data segment for memory 0: 0x00, i32.const addr, end, len, bytes
                expr = b"\x41" + _sleb128(addr) + b"\x0b"
                data_entries.append(b"\x00" + expr + _uleb128(len(raw)) + raw)
            sections.append(_wasm_section(11, _wasm_vec(data_entries)))

        wasm_bytes = b"\x00asm\x01\x00\x00\x00" + b"".join(sections)
        return wasm_bytes, exported_meta

    def _emit_func(self, fn: FnDecl, _struct) -> bytes:
        locals_map: Dict[str, Tuple[int, str]] = {}
        extra_locals: List[int] = []
        for idx, p in enumerate(fn.params):
            locals_map[p.name] = (idx, p.type_name)

        def alloc_local(name: str, ty: str) -> int:
            idx = len(fn.params) + len(extra_locals)
            extra_locals.append(self._wtype(ty))
            locals_map[name] = (idx, ty)
            return idx

        def alloc_temp(ty: str) -> int:
            idx = len(fn.params) + len(extra_locals)
            extra_locals.append(self._wtype(ty))
            return idx

        code = bytearray()
        ctrl_stack: List[str] = []  # tracks 'if' vs 'loop' nesting for break/continue depths

        def infer_expr_type(expr) -> str:
            if isinstance(expr, IntLit):
                return "i32"
            if isinstance(expr, FloatLit):
                return "f32"
            if isinstance(expr, BoolLit):
                return "bool"
            if isinstance(expr, StrLit):
                return "str"
            if isinstance(expr, Ident):
                if expr.name in locals_map:
                    return locals_map[expr.name][1]
                raise _WasmFallbackNeeded(f"Unknown identifier '{expr.name}' in WASM emitter")
            if isinstance(expr, UnaryOp):
                if expr.op == "!":
                    return "bool"
                return infer_expr_type(expr.expr)
            if isinstance(expr, BinOp):
                if expr.op in ("==", "!=", "<", "<=", ">", ">=", "&&", "||"):
                    return "bool"
                lt = infer_expr_type(expr.left)
                rt = infer_expr_type(expr.right)
                for pref in ("f64", "f32", "i64", "i32"):
                    if lt == pref or rt == pref:
                        return pref
                return lt
            if isinstance(expr, CallExpr):
                cast_map = {"i32": "i32", "i64": "i64", "f32": "f32", "f64": "f64", "bool": "bool",
                            "to_i32": "i32", "to_i64": "i64", "to_f32": "f32", "to_f64": "f64"}
                if expr.callee in cast_map:
                    return cast_map[expr.callee]
                if expr.callee in ("sqrt", "abs", "abs_f32", "floor", "ceil"):
                    return "f32" if expr.callee == "abs_f32" else (infer_expr_type(expr.args[0]) if expr.args else "f32")
                if expr.callee in ("min", "max", "min_f32", "max_f32"):
                    return "f32" if expr.callee.endswith("_f32") else (infer_expr_type(expr.args[0]) if expr.args else "f32")
                if expr.callee in self.func_sigs:
                    return self.func_sigs[expr.callee][1]
                if expr.callee in ("print", "println"):
                    return "void"
                raise _WasmFallbackNeeded(f"Function '{expr.callee}' is not in the pure-WASM subset")
            raise _WasmFallbackNeeded(f"Expression '{type(expr).__name__}' requires Emscripten WASM runtime")

        def emit_convert(from_ty: str, to_ty: str):
            if from_ty == to_ty or (from_ty in ("i32", "bool") and to_ty in ("i32", "bool")):
                return
            conv = {
                ("i32", "i64"): b"\xac",  # i64.extend_i32_s
                ("i64", "i32"): b"\xa7",  # i32.wrap_i64
                ("i32", "f32"): b"\xb2",  # f32.convert_i32_s
                ("i32", "f64"): b"\xb7",  # f64.convert_i32_s
                ("i64", "f32"): b"\xb4",  # f32.convert_i64_s
                ("i64", "f64"): b"\xb9",  # f64.convert_i64_s
                ("f32", "i32"): b"\xa8",  # i32.trunc_f32_s
                ("f32", "i64"): b"\xae",  # i64.trunc_f32_s
                ("f64", "i32"): b"\xaa",  # i32.trunc_f64_s
                ("f64", "i64"): b"\xb0",  # i64.trunc_f64_s
                ("f32", "f64"): b"\xbb",  # f64.promote_f32
                ("f64", "f32"): b"\xb6",  # f32.demote_f64
            }
            op = conv.get((from_ty, to_ty))
            if op is None:
                raise _WasmFallbackNeeded(f"Unsupported WASM cast {from_ty} -> {to_ty}")
            code.extend(op)

        def emit_expr(expr, target_ty: Optional[str] = None) -> str:
            if isinstance(expr, IntLit):
                v = int(expr.value, 0)
                if target_ty == "i64":
                    code.append(0x42)
                    code.extend(_sleb128(v))
                    return "i64"
                if target_ty == "f32":
                    code.append(0x43)
                    code.extend(_struct.pack("<f", float(v)))
                    return "f32"
                if target_ty == "f64":
                    code.append(0x44)
                    code.extend(_struct.pack("<d", float(v)))
                    return "f64"
                code.append(0x41)
                code.extend(_sleb128(v))
                return "i32"

            if isinstance(expr, FloatLit):
                fv = float(expr.value)
                if target_ty == "f64":
                    code.append(0x44)
                    code.extend(_struct.pack("<d", fv))
                    return "f64"
                code.append(0x43)
                code.extend(_struct.pack("<f", fv))
                return "f32"

            if isinstance(expr, BoolLit):
                code.append(0x41)
                code.extend(_sleb128(1 if expr.value == "true" else 0))
                return "bool"

            if isinstance(expr, Ident):
                if expr.name not in locals_map:
                    raise _WasmFallbackNeeded(f"Unknown identifier '{expr.name}'")
                lidx, lty = locals_map[expr.name]
                code.append(0x20)
                code.extend(_uleb128(lidx))
                if target_ty and target_ty != lty:
                    emit_convert(lty, target_ty)
                    return target_ty
                return lty

            if isinstance(expr, UnaryOp):
                if expr.op == "!":
                    emit_expr(expr.expr, "i32")
                    code.append(0x45)  # i32.eqz
                    return "bool"
                if expr.op == "-":
                    et = target_ty or infer_expr_type(expr.expr)
                    if et == "f32":
                        emit_expr(expr.expr, "f32")
                        code.append(0x8C)  # f32.neg
                        return "f32"
                    if et == "f64":
                        emit_expr(expr.expr, "f64")
                        code.append(0x9A)  # f64.neg
                        return "f64"
                    if et == "i64":
                        code.append(0x42); code.extend(_sleb128(0))
                        emit_expr(expr.expr, "i64")
                        code.append(0x7D)  # i64.sub
                        return "i64"
                    code.append(0x41); code.extend(_sleb128(0))
                    emit_expr(expr.expr, "i32")
                    code.append(0x6B)  # i32.sub
                    return "i32"
                if expr.op == "~":
                    et = target_ty or infer_expr_type(expr.expr)
                    if et == "i64":
                        emit_expr(expr.expr, "i64")
                        code.append(0x42); code.extend(_sleb128(-1))
                        code.append(0x85)  # i64.xor
                        return "i64"
                    emit_expr(expr.expr, "i32")
                    code.append(0x41); code.extend(_sleb128(-1))
                    code.append(0x73)  # i32.xor
                    return "i32"
                raise _WasmFallbackNeeded(f"Unsupported unary op '{expr.op}'")

            if isinstance(expr, BinOp):
                if expr.op in ("&&", "||"):
                    emit_expr(expr.left, "i32")
                    emit_expr(expr.right, "i32")
                    code.append(0x71 if expr.op == "&&" else 0x72)
                    return "bool"

                lt = infer_expr_type(expr.left)
                rt = infer_expr_type(expr.right)
                common = lt
                for pref in ("f64", "f32", "i64", "i32"):
                    if lt == pref or rt == pref:
                        common = pref
                        break
                if target_ty in ("f64", "f32", "i64") and expr.op not in ("==", "!=", "<", "<=", ">", ">="):
                    if common == "i32":
                        common = target_ty

                emit_expr(expr.left, common)
                emit_expr(expr.right, common)

                if expr.op in ("==", "!=", "<", "<=", ">", ">="):
                    cmp_ops = {
                        "i32": {"==": 0x46, "!=": 0x47, "<": 0x48, ">": 0x4A, "<=": 0x4C, ">=": 0x4E},
                        "bool": {"==": 0x46, "!=": 0x47, "<": 0x48, ">": 0x4A, "<=": 0x4C, ">=": 0x4E},
                        "i64": {"==": 0x51, "!=": 0x52, "<": 0x53, ">": 0x55, "<=": 0x57, ">=": 0x59},
                        "f32": {"==": 0x5B, "!=": 0x5C, "<": 0x5D, ">": 0x5E, "<=": 0x5F, ">=": 0x60},
                        "f64": {"==": 0x61, "!=": 0x62, "<": 0x63, ">": 0x64, "<=": 0x65, ">=": 0x66},
                    }
                    code.append(cmp_ops[common][expr.op])
                    return "bool"

                arith_ops = {
                    "i32": {"+": 0x6A, "-": 0x6B, "*": 0x6C, "/": 0x6D, "%": 0x6F, "&": 0x71, "|": 0x72, "^": 0x73, "<<": 0x74, ">>": 0x75},
                    "i64": {"+": 0x7C, "-": 0x7D, "*": 0x7E, "/": 0x7F, "%": 0x81, "&": 0x83, "|": 0x84, "^": 0x85, "<<": 0x86, ">>": 0x87},
                    "f32": {"+": 0x92, "-": 0x93, "*": 0x94, "/": 0x95},
                    "f64": {"+": 0xA0, "-": 0xA1, "*": 0xA2, "/": 0xA3},
                }
                if expr.op not in arith_ops.get(common, {}):
                    raise _WasmFallbackNeeded(f"Unsupported WASM op '{expr.op}' on '{common}'")
                code.append(arith_ops[common][expr.op])
                if target_ty and target_ty != common:
                    emit_convert(common, target_ty)
                    return target_ty
                return common

            if isinstance(expr, CallExpr):
                cast_map = {"i32": "i32", "i64": "i64", "f32": "f32", "f64": "f64", "bool": "bool",
                            "to_i32": "i32", "to_i64": "i64", "to_f32": "f32", "to_f64": "f64"}
                if expr.callee in cast_map and len(expr.args) == 1:
                    dst = cast_map[expr.callee]
                    src_ty = emit_expr(expr.args[0])
                    emit_convert(src_ty, dst)
                    if target_ty and target_ty != dst:
                        emit_convert(dst, target_ty)
                        return target_ty
                    return dst

                if expr.callee in ("sqrt", "abs", "abs_f32", "floor", "ceil") and len(expr.args) == 1:
                    op_name = "abs" if expr.callee == "abs_f32" else expr.callee
                    at = target_ty if target_ty in ("f32", "f64") else infer_expr_type(expr.args[0])
                    if at not in ("f32", "f64"):
                        at = "f32"
                    emit_expr(expr.args[0], at)
                    mops = {
                        "f32": {"abs": 0x8B, "ceil": 0x8D, "floor": 0x8E, "sqrt": 0x91},
                        "f64": {"abs": 0x99, "ceil": 0x9B, "floor": 0x9C, "sqrt": 0x9F},
                    }
                    code.append(mops[at][op_name])
                    return at

                if expr.callee in ("min", "max", "min_f32", "max_f32") and len(expr.args) == 2:
                    op_name = expr.callee.replace("_f32", "")
                    at = target_ty if target_ty in ("f32", "f64") else infer_expr_type(expr.args[0])
                    if at not in ("f32", "f64"):
                        at = "f32"
                    emit_expr(expr.args[0], at)
                    emit_expr(expr.args[1], at)
                    mops = {
                        "f32": {"min": 0x96, "max": 0x97},
                        "f64": {"min": 0xA4, "max": 0xA5},
                    }
                    code.append(mops[at][op_name])
                    return at

                if expr.callee in ("print", "println"):
                    for arg in expr.args:
                        if isinstance(arg, StrLit):
                            addr, slen = self._intern_str(arg.value)
                            code.append(0x41); code.extend(_sleb128(addr))
                            code.append(0x41); code.extend(_sleb128(slen))
                            code.append(0x10); code.extend(_uleb128(self.import_idx["print_str"]))
                        else:
                            at = emit_expr(arg)
                            imp = {
                                "i32": "print_i32",
                                "bool": "print_i32",
                                "i64": "print_i64",
                                "f32": "print_f32",
                                "f64": "print_f64",
                            }.get(at)
                            if not imp:
                                raise _WasmFallbackNeeded(f"print() arg type '{at}' not supported in pure-WASM")
                            code.append(0x10); code.extend(_uleb128(self.import_idx[imp]))
                    code.append(0x10); code.extend(_uleb128(self.import_idx["print_nl"]))
                    return "void"

                if expr.callee in self.func_idx:
                    p_tys, ret_ty = self.func_sigs[expr.callee]
                    for arg, pty in zip(expr.args, p_tys):
                        emit_expr(arg, pty)
                    code.append(0x10)
                    code.extend(_uleb128(self.func_idx[expr.callee]))
                    if target_ty and ret_ty != "void" and target_ty != ret_ty:
                        emit_convert(ret_ty, target_ty)
                        return target_ty
                    return ret_ty

                raise _WasmFallbackNeeded(f"Function '{expr.callee}' requires Emscripten WASM runtime")

            raise _WasmFallbackNeeded(f"Expression '{type(expr).__name__}' requires Emscripten WASM runtime")

        def emit_stmts(stmts: list):
            for st in stmts:
                if isinstance(st, LetStmt):
                    lty = st.type_name or infer_expr_type(st.expr)
                    lidx = alloc_local(st.name, lty)
                    emit_expr(st.expr, lty)
                    code.append(0x21)  # local.set
                    code.extend(_uleb128(lidx))

                elif isinstance(st, AssignStmt):
                    if not isinstance(st.target, Ident) or st.target.name not in locals_map:
                        raise _WasmFallbackNeeded("Complex assignment targets require Emscripten WASM runtime")
                    lidx, lty = locals_map[st.target.name]
                    if st.op == "=":
                        emit_expr(st.expr, lty)
                    else:
                        base_op = st.op[:-1]
                        code.append(0x20); code.extend(_uleb128(lidx))
                        emit_expr(st.expr, lty)
                        op_map = {
                            "i32": {"+": 0x6A, "-": 0x6B, "*": 0x6C, "/": 0x6D, "%": 0x6F, "&": 0x71, "|": 0x72, "^": 0x73, "<<": 0x74, ">>": 0x75},
                            "i64": {"+": 0x7C, "-": 0x7D, "*": 0x7E, "/": 0x7F, "%": 0x81, "&": 0x83, "|": 0x84, "^": 0x85, "<<": 0x86, ">>": 0x87},
                            "f32": {"+": 0x92, "-": 0x93, "*": 0x94, "/": 0x95},
                            "f64": {"+": 0xA0, "-": 0xA1, "*": 0xA2, "/": 0xA3},
                        }
                        if base_op not in op_map.get(lty, {}):
                            raise _WasmFallbackNeeded(f"Compound op '{st.op}' on '{lty}' not supported")
                        code.append(op_map[lty][base_op])
                    code.append(0x21)
                    code.extend(_uleb128(lidx))

                elif isinstance(st, BreakStmt):
                    depth = 0
                    for k in reversed(ctrl_stack):
                        if k == "loop":
                            depth += 1  # target outer block enclosing the loop
                            break
                        depth += 1
                    code.append(0x0C); code.extend(_uleb128(depth))

                elif isinstance(st, ContinueStmt):
                    depth = 0
                    for k in reversed(ctrl_stack):
                        if k == "loop":
                            break
                        depth += 1
                    code.append(0x0C); code.extend(_uleb128(depth))

                elif isinstance(st, IfStmt):
                    emit_expr(st.cond, "i32")
                    code.extend(b"\x04\x40")  # if (void)
                    ctrl_stack.append("if")
                    emit_stmts(st.then_body)
                    if st.else_body:
                        code.append(0x05)  # else
                        emit_stmts(st.else_body)
                    ctrl_stack.pop()
                    code.append(0x0B)  # end

                elif isinstance(st, WhileStmt):
                    # block { loop { if (!cond) br 1; body; br 0; } }
                    code.extend(b"\x02\x40")  # block
                    code.extend(b"\x03\x40")  # loop
                    emit_expr(st.cond, "i32")
                    code.append(0x45)         # i32.eqz
                    code.extend(b"\x0d\x01")  # br_if 1 (exit block)
                    ctrl_stack.append("loop")
                    emit_stmts(st.body)
                    ctrl_stack.pop()
                    code.extend(b"\x0c\x00")  # br 0 (continue loop)
                    code.append(0x0B)         # end loop
                    code.append(0x0B)         # end block

                elif isinstance(st, ForRangeStmt):
                    lvar = alloc_local(st.var, "i32")
                    lend = alloc_temp("i32")
                    emit_expr(st.start, "i32")
                    code.append(0x21); code.extend(_uleb128(lvar))
                    emit_expr(st.end, "i32")
                    code.append(0x21); code.extend(_uleb128(lend))
                    code.extend(b"\x02\x40")  # block
                    code.extend(b"\x03\x40")  # loop
                    code.append(0x20); code.extend(_uleb128(lvar))
                    code.append(0x20); code.extend(_uleb128(lend))
                    code.append(0x4E)         # i32.ge_s
                    code.extend(b"\x0d\x01")  # br_if 1
                    emit_stmts(st.body)
                    # var += 1
                    code.append(0x20); code.extend(_uleb128(lvar))
                    code.append(0x41); code.extend(_sleb128(1))
                    code.append(0x6A)         # i32.add
                    code.append(0x21); code.extend(_uleb128(lvar))
                    code.extend(b"\x0c\x00")  # br 0
                    code.append(0x0B)         # end loop
                    code.append(0x0B)         # end block

                elif isinstance(st, ReturnStmt):
                    if st.expr is not None:
                        emit_expr(st.expr, fn.ret_type)
                    code.append(0x0F)  # return

                elif isinstance(st, ExprStmt):
                    rt = emit_expr(st.expr)
                    if rt != "void":
                        code.append(0x1A)  # drop

                else:
                    raise _WasmFallbackNeeded(f"Statement '{type(st).__name__}' requires Emscripten WASM runtime")

        emit_stmts(fn.body)
        # Ensure implicit default return value for non-void functions if control reaches end
        if fn.ret_type != "void":
            if fn.ret_type == "i64":
                code.append(0x42); code.extend(_sleb128(0))
            elif fn.ret_type == "f32":
                code.append(0x43); code.extend(_struct.pack("<f", 0.0))
            elif fn.ret_type == "f64":
                code.append(0x44); code.extend(_struct.pack("<d", 0.0))
            else:
                code.append(0x41); code.extend(_sleb128(0))
        code.append(0x0B)  # end function

        # Compress local declarations into (count, valtype) groups
        local_groups = []
        for wt in extra_locals:
            if local_groups and local_groups[-1][1] == wt:
                local_groups[-1][0] += 1
            else:
                local_groups.append([1, wt])
        locals_bytes = _uleb128(len(local_groups)) + b"".join(
            _uleb128(cnt) + bytes([wt]) for cnt, wt in local_groups
        )
        body = locals_bytes + bytes(code)
        return _uleb128(len(body)) + body


def _generate_wasm_wrappers(wasm_path: str, exported_meta: List[Dict[str, object]]) -> Tuple[str, str]:
    base = os.path.splitext(wasm_path)[0]
    wasm_name = os.path.basename(wasm_path)
    mjs_path = base + ".wasm.mjs"
    html_path = base + ".wasm.html"

    mjs_code = f'''// Generated by cadlc --target wasm
// Run with Node.js: node {os.path.basename(mjs_path)}
import {{ readFile }} from "node:fs/promises";
import {{ fileURLToPath }} from "node:url";
import {{ dirname, join }} from "node:path";

export async function loadCadlWasm(wasmUrlOrPath = "{wasm_name}") {{
  let mem = null;
  let lineBuf = [];
  const flushLine = () => {{
    console.log(lineBuf.join(" "));
    lineBuf = [];
  }};
  const imports = {{
    env: {{
      print_i32: (v) => lineBuf.push(String(v)),
      print_i64: (v) => lineBuf.push(String(v)),
      print_f32: (v) => lineBuf.push(Number(v).toPrecision(6).replace(/\\.?0+$/, "")),
      print_f64: (v) => lineBuf.push(String(v)),
      print_str: (ptr, len) => {{
        const bytes = new Uint8Array(mem.buffer, ptr, len);
        lineBuf.push(new TextDecoder("utf-8").decode(bytes));
      }},
      print_nl: flushLine,
    }},
  }};

  let bytes;
  if (typeof window === "undefined") {{
    const here = dirname(fileURLToPath(import.meta.url));
    bytes = await readFile(join(here, wasmUrlOrPath));
  }} else {{
    const resp = await fetch(wasmUrlOrPath);
    bytes = await resp.arrayBuffer();
  }}
  const {{ instance }} = await WebAssembly.instantiate(bytes, imports);
  mem = instance.exports.memory;
  return instance.exports;
}}

if (typeof process !== "undefined" && process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {{
  const exports = await loadCadlWasm();
  if (typeof exports.main === "function") {{
    exports.main();
  }}
}}
'''
    with open(mjs_path, "w", encoding="utf-8") as f:
        f.write(mjs_code)

    meta_json = json.dumps(exported_meta)
    html_code = f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>{wasm_name} - CADL WebAssembly</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 2rem; }}
  h1 {{ color: #38bdf8; margin-bottom: .25rem; }}
  .sub {{ color: #94a3b8; margin-bottom: 1.5rem; font-size: .9rem; }}
  pre {{ background: #1e293b; padding: 1rem; border-radius: 8px; border: 1px solid #334155; min-height: 80px; }}
  .fn-card {{ background: #1e293b; padding: 1rem; border-radius: 8px; margin-bottom: .75rem; border: 1px solid #334155; }}
  input {{ background: #0f172a; color: #f8fafc; border: 1px solid #475569; border-radius: 4px; padding: .3rem .5rem; width: 90px; margin-right: .5rem; }}
  button {{ background: #0284c7; color: #fff; border: none; border-radius: 4px; padding: .35rem .8rem; cursor: pointer; font-weight: 600; }}
  button:hover {{ background: #0369a1; }}
  .res {{ margin-left: .75rem; color: #4ade80; font-family: monospace; }}
</style>
</head>
<body>
  <h1>{wasm_name}</h1>
  <div class="sub">Module: <code>{wasm_name}</code> (serve via <code>python -m http.server</code> to run in browser)</div>
  <h3>stdout (main)</h3>
  <pre id="out">Loading {wasm_name}...</pre>
  <h3>Exported CADL Functions</h3>
  <div id="fns"></div>
<script type="module">
const META = {meta_json};
const outEl = document.getElementById("out");
let mem = null, lineBuf = [], lines = [];
const imports = {{
  env: {{
    print_i32: v => lineBuf.push(String(v)),
    print_i64: v => lineBuf.push(String(v)),
    print_f32: v => lineBuf.push(Number(v).toPrecision(6)),
    print_f64: v => lineBuf.push(String(v)),
    print_str: (ptr, len) => lineBuf.push(new TextDecoder("utf-8").decode(new Uint8Array(mem.buffer, ptr, len))),
    print_nl: () => {{ lines.push(lineBuf.join(" ")); lineBuf = []; outEl.textContent = lines.join("\\n"); }},
  }},
}};
const resp = await fetch("{wasm_name}");
const {{ instance }} = await WebAssembly.instantiate(await resp.arrayBuffer(), imports);
mem = instance.exports.memory;
outEl.textContent = "";
if (typeof instance.exports.main === "function") instance.exports.main();
if (!lines.length) outEl.textContent = "(no stdout)";

const fnsEl = document.getElementById("fns");
for (const fn of META) {{
  const card = document.createElement("div");
  card.className = "fn-card";
  const sig = `${{fn.name}}(${{fn.params.map(p => p.name + ": " + p.type).join(", ")}}) -> ${{fn.ret}}`;
  card.innerHTML = `<div style="margin-bottom:.5rem;font-family:monospace;color:#7dd3fc">${{sig}}</div>`;
  const inputs = fn.params.map(p => {{
    const inp = document.createElement("input");
    inp.placeholder = p.name;
    inp.value = p.type.startsWith("f") ? "1.0" : "10";
    card.appendChild(inp);
    return {{ inp, type: p.type }};
  }});
  const btn = document.createElement("button");
  btn.textContent = "Call";
  const resSpan = document.createElement("span");
  resSpan.className = "res";
  btn.onclick = () => {{
    const args = inputs.map(({{ inp, type }}) => type === "i64" ? BigInt(inp.value) : Number(inp.value));
    const t0 = performance.now();
    const r = instance.exports[fn.name](...args);
    const dt = (performance.now() - t0).toFixed(3);
    resSpan.textContent = `=> ${{r === undefined ? "void" : r}} (${{dt}} ms)`;
  }};
  card.appendChild(btn);
  card.appendChild(resSpan);
  fnsEl.appendChild(card);
}}
</script>
</body>
</html>
'''
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_code)
    return mjs_path, html_path


def compile_wasm(
    funcs: List[FnDecl],
    c_code: str,
    out_path: str,
    frontend_ms: float,
    num_files: int,
    run_after: bool = False,
):
    if not out_path.endswith(".wasm"):
        out_path = os.path.splitext(out_path)[0] + ".wasm"
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    t0 = time.perf_counter()
    try:
        wasm_bytes, exported_meta = WasmEmitter(funcs).emit()
        with open(out_path, "wb") as f:
            f.write(wasm_bytes)
        mjs_path, html_path = _generate_wasm_wrappers(out_path, exported_meta)
        wasm_ms = (time.perf_counter() - t0) * 1000.0
        print(f"[cadlc] built {out_path} ({len(wasm_bytes)} bytes, {len(exported_meta)} exports)")
        print(f"             checked {num_files} file(s) in {frontend_ms:.2f} ms | wasm emit in {wasm_ms:.2f} ms")
        print(f"             wrappers: {os.path.basename(mjs_path)} (Node.js/ESM), {os.path.basename(html_path)} (Browser)")
        if run_after:
            node = shutil.which("node")
            if not node:
                print("Note: install Node.js to execute `.wasm` directly from `cadlc run --target wasm`.", file=sys.stderr)
                return
            print("-" * 62, flush=True)
            res = subprocess.run([node, mjs_path])
            if res.returncode != 0:
                sys.exit(res.returncode)
        return
    except _WasmFallbackNeeded as fb:
        emcc = shutil.which("emcc")
        if emcc:
            js_out = os.path.splitext(out_path)[0] + ".js"
            with tempfile.TemporaryDirectory(prefix="cadl_wasm_") as tmp:
                c_path = os.path.join(tmp, "out.c")
                with open(c_path, "w", encoding="utf-8") as f:
                    f.write(c_code)
                res = subprocess.run([emcc, "-O3", c_path, "-o", js_out], capture_output=True, text=True)
                if res.returncode != 0:
                    print("Emscripten compiler error:\n", res.stderr, file=sys.stderr)
                    sys.exit(1)
            wasm_ms = (time.perf_counter() - t0) * 1000.0
            print(f"[cadlc] Built WASM via emcc: {js_out} + {out_path} in {wasm_ms:.1f} ms")
            if run_after and shutil.which("node"):
                print("-" * 62, flush=True)
                subprocess.run([shutil.which("node"), js_out])
            return
        print(
            f"[cadlc] --target wasm fallback notice: {fb}\n"
            f"  The built-in zero-dependency WASM emitter compiles pure compute CADL\n"
            f"  (i32/i64/f32/f64/bool, loops, recursion, math, print).\n"
            f"  For full C runtime features (vec/map/fs/net), install Emscripten (`emcc`) in PATH.",
            file=sys.stderr,
        )
        sys.exit(1)

"""CADL project manifest (cadl.toml), built-in package registry & source formatter."""
import os
import re
from typing import Dict, List, Optional

def _parse_cadl_toml(path: str) -> Dict[str, object]:
    """Read cadl.toml using Python 3.11+ tomllib (or lightweight fallback)."""
    try:
        import tomllib
        with open(path, "rb") as f:
            return tomllib.load(f)
    except Exception:
        data: Dict[str, object] = {"package": {}, "build": {}}
        sec = "package"
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                if line.startswith("[") and line.endswith("]"):
                    sec = line[1:-1].strip()
                    data.setdefault(sec, {})
                elif "=" in line:
                    k, v = [x.strip() for x in line.split("=", 1)]
                    if v.startswith('"') and v.endswith('"'):
                        val: object = v[1:-1]
                    elif v in ("true", "false"):
                        val = (v == "true")
                    elif v.startswith("[") and v.endswith("]"):
                        inner = v[1:-1].strip()
                        val = [x.strip().strip('"').strip("'") for x in inner.split(",") if x.strip()] if inner else []
                    else:
                        val = v
                    data.setdefault(sec, {})[k] = val
        return data


def _find_manifest(start_dir: str = ".") -> Optional[str]:
    cand = os.path.join(os.path.abspath(start_dir), "cadl.toml")
    return cand if os.path.isfile(cand) else None



# =====================================================================
# Package Manager
# =====================================================================

BUILTIN_PACKAGES: Dict[str, Dict[str, str]] = {
    "std_math": {
        "version": "1.0.0",
        "description": "Game & scientific interpolation, angle conversion, and epsilon math",
        "source": """// std_math v1.0.0 - CADL Standard Package
fn lerp(a: f32, b: f32, t: f32) -> f32 {
    return a + (b - a) * t
}

fn clamp_f32(v: f32, lo: f32, hi: f32) -> f32 {
    if v < lo { return lo }
    if v > hi { return hi }
    return v
}

fn smoothstep(edge0: f32, edge1: f32, x: f32) -> f32 {
    let t: f32 = clamp_f32((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)
}

fn remap(v: f32, in_min: f32, in_max: f32, out_min: f32, out_max: f32) -> f32 {
    let t: f32 = (v - in_min) / (in_max - in_min)
    return out_min + (out_max - out_min) * t
}

fn deg_to_rad(deg: f32) -> f32 {
    return deg * 0.0174532925
}

fn rad_to_deg(rad: f32) -> f32 {
    return rad * 57.2957795
}

fn approx_eq(a: f32, b: f32, eps: f32) -> bool {
    let mut d: f32 = a - b
    if d < 0.0 { d = -d }
    return d <= eps
}
""",
    },
    "std_stats": {
        "version": "1.0.0",
        "description": "Descriptive statistics over vec<f32> (sum, mean, min, max, variance, std_dev)",
        "source": """// std_stats v1.0.0 - CADL Standard Package
fn sum_f32(v: vec<f32>) -> f32 {
    let mut total: f32 = 0.0
    for i in 0..v.len {
        total += v[i]
    }
    return total
}

fn mean_f32(v: vec<f32>) -> f32 {
    if v.len == 0 { return 0.0 }
    return sum_f32(v) / to_f32(v.len)
}

fn min_f32(v: vec<f32>) -> f32 {
    if v.len == 0 { return 0.0 }
    let mut m: f32 = v[0]
    for i in 1..v.len {
        if v[i] < m { m = v[i] }
    }
    return m
}

fn max_f32(v: vec<f32>) -> f32 {
    if v.len == 0 { return 0.0 }
    let mut m: f32 = v[0]
    for i in 1..v.len {
        if v[i] > m { m = v[i] }
    }
    return m
}

fn variance_f32(v: vec<f32>) -> f32 {
    if v.len == 0 { return 0.0 }
    let avg: f32 = mean_f32(v)
    let mut acc: f32 = 0.0
    for i in 0..v.len {
        let d: f32 = v[i] - avg
        acc += d * d
    }
    return acc / to_f32(v.len)
}

fn std_dev_f32(v: vec<f32>) -> f32 {
    return sqrt(variance_f32(v))
}
""",
    },
    "std_color": {
        "version": "1.0.0",
        "description": "Packed 24-bit RGB color packing, channel extraction, and linear blending",
        "source": """// std_color v1.0.0 - CADL Standard Package
fn rgb_pack(r: i32, g: i32, b: i32) -> i32 {
    return r * 65536 + g * 256 + b
}

fn rgb_r(c: i32) -> i32 {
    return (c / 65536) % 256
}

fn rgb_g(c: i32) -> i32 {
    return (c / 256) % 256
}

fn rgb_b(c: i32) -> i32 {
    return c % 256
}

fn rgb_lerp(c1: i32, c2: i32, t: f32) -> i32 {
    let r: i32 = to_i32(to_f32(rgb_r(c1)) + (to_f32(rgb_r(c2)) - to_f32(rgb_r(c1))) * t)
    let g: i32 = to_i32(to_f32(rgb_g(c1)) + (to_f32(rgb_g(c2)) - to_f32(rgb_g(c1))) * t)
    let b: i32 = to_i32(to_f32(rgb_b(c1)) + (to_f32(rgb_b(c2)) - to_f32(rgb_b(c1))) * t)
    return rgb_pack(r, g, b)
}
""",
    },
    "std_crypto": {
        "version": "1.0.0",
        "description": "FIPS 180-4 SHA-256, HMAC-SHA256, constant-time compare & OS CSPRNG",
        "source": """// std_crypto v1.0.0 - CADL Standard Package (zero external DLLs)
fn sha256_hex(text: str) -> str {
    return _cadl_sha256_hex(text)
}

fn hmac_sha256_hex(key: str, msg: str) -> str {
    return _cadl_hmac_sha256_hex(key, msg)
}

fn ct_eq(a: str, b: str) -> bool {
    return _cadl_ct_eq(a, b)
}

fn rand_hex(num_bytes: i32) -> str {
    return _cadl_rand_hex(num_bytes)
}
""",
    },
    "std_time": {
        "version": "1.0.0",
        "description": "Unix epoch (s/ms), UTC ISO-8601 timestamps, sleep_ms & timers",
        "source": """// std_time v1.0.0 - CADL Standard Package (zero external DLLs)
fn unix_secs() -> i64 {
    return _cadl_unix_secs()
}

fn unix_ms() -> i64 {
    return _cadl_unix_ms()
}

fn iso_utc_now() -> str {
    return _cadl_iso_utc_now()
}

fn unix_to_iso(secs: i64) -> str {
    return _cadl_unix_to_iso(secs)
}

fn sleep_ms(ms: i32) {
    _cadl_sleep_ms(ms)
}

fn timer_ms() -> f64 {
    return clock_ms()
}
""",
    },
    "std_csv": {
        "version": "1.0.0",
        "description": "RFC 4180 CSV parser (quoted fields, escaped quotes) & escaper",
        "source": """// std_csv v1.0.0 - CADL Standard Package (zero external DLLs)
fn count_cols(line: str) -> i32 {
    return _cadl_csv_count_cols(line)
}

fn get(line: str, col: i32) -> str {
    return _cadl_csv_get(line, col)
}

fn escape(field: str) -> str {
    return _cadl_csv_escape(field)
}

fn count_rows(text: str) -> i32 {
    return _cadl_csv_count_rows(text)
}

fn row(text: str, index: i32) -> str {
    return _cadl_csv_row(text, index)
}
""",
    },
    "std_regex": {
        "version": "1.0.0",
        "description": "Lightweight zero-DLL regex engine (^, $, ., *, +, ?, [...], \\d/\\w/\\s)",
        "source": """// std_regex v1.0.0 - CADL Standard Package (zero external DLLs)
fn match_any(pattern: str, text: str) -> bool {
    return _cadl_regex_match(pattern, text)
}

fn full_match(pattern: str, text: str) -> bool {
    return _cadl_regex_full_match(pattern, text)
}

fn find_pos(pattern: str, text: str) -> i32 {
    return _cadl_regex_find_pos(pattern, text)
}

fn replace_first(pattern: str, text: str, replacement: str) -> str {
    return _cadl_regex_replace_first(pattern, text, replacement)
}
""",
    },
    "std_bench": {
        "version": "1.0.0",
        "description": "Lightweight micro-benchmark throughput helpers",
        "source": """// std_bench v1.0.0 - CADL Standard Package
fn bench_ops_per_sec(iters: i32, elapsed_ms: f64) -> f64 {
    if elapsed_ms <= 0.0 { return 0.0 }
    return (to_f32(iters) * 1000.0) / elapsed_ms
}

fn bench_report(label: str, iters: i32, elapsed_ms: f64) {
    let ops: f64 = bench_ops_per_sec(iters, elapsed_ms)
    println("[bench]", label, "->", iters, "iters in", elapsed_ms, "ms (", ops, "ops/s)")
}
""",
    },
}




def format_cadl_source(text: str) -> str:
    """Deterministic 4-space CADL formatter (preserves strings & comments)."""
    out_lines: List[str] = []
    indent = 0
    prev_blank = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            if not prev_blank and out_lines:
                out_lines.append("")
                prev_blank = True
            continue
        prev_blank = False

        # Count leading closing braces before indenting this line
        lead_close = 0
        for ch in stripped:
            if ch == "}":
                lead_close += 1
            else:
                break
        line_indent = max(0, indent - lead_close)
        out_lines.append(("    " * line_indent) + stripped)

        # Update brace depth ignoring string literals and // comments
        in_str = False
        esc = False
        opens = 0
        closes = 0
        idx = 0
        n = len(stripped)
        while idx < n:
            ch = stripped[idx]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "/" and idx + 1 < n and stripped[idx + 1] == "/":
                    break
                elif ch == "{":
                    opens += 1
                elif ch == "}":
                    closes += 1
            idx += 1
        indent = max(0, indent + opens - closes)

    while out_lines and out_lines[-1] == "":
        out_lines.pop()
    return "\n".join(out_lines) + "\n"



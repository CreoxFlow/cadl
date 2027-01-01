#!/usr/bin/env python3
"""CADL v15B Verification Suite: Unified @vertex/@fragment Shaders, GLSL 330/ES300 & Compile-Time Checks."""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
EXE = os.path.join(ROOT, "cadlc_native.exe" if os.name == "nt" else "cadlc_native")
TEST_FILE = os.path.join(ROOT, "tests", "23_v15_shaders", "test_v15b_shaders.cadl")


def run(cmd, cwd=ROOT, expect_ok=True):
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if expect_ok and res.returncode != 0:
        print(f"FAIL: {' '.join(cmd)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        sys.exit(1)
    return res


def check_error(code, expected_err, label):
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "bad.cadl")
        with open(p, "w", encoding="utf-8") as f:
            f.write(code)
        res = run([EXE, "check", p], expect_ok=False)
        out = res.stdout + res.stderr
        assert res.returncode != 0 and expected_err in out, f"{label}: expected {expected_err}, got:\n{out}"


def main():
    if not os.path.exists(EXE):
        print(f"FAIL: {EXE} not found.")
        sys.exit(1)

    # 1. Run end-to-end unified shader test (CPU shader eval + GLSL 330/ES300 + gfx.use_shader)
    r1 = run([EXE, "run", TEST_FILE, "--no-cache"])
    assert "PASS: v15B unified @vertex/@fragment shaders" in r1.stdout, r1.stdout

    # 2. Verify CLI `cadlc emit-glsl` for both GLSL 330 core and GLSL ES 300
    g330 = run([EXE, "emit-glsl", TEST_FILE]).stdout
    assert "#version 330 core" in g330 and "gl_Position =" in g330 and "_cadl_frag_color =" in g330, g330

    ges3 = run([EXE, "emit-glsl", TEST_FILE, "--es300"]).stdout
    assert "#version 300 es" in ges3 and "precision highp float;" in ges3 and "uniform vec3 u_sun_dir;" in ges3, ges3

    # 3. Compile-time error E0408: wrong uniform struct passed to gfx.use_shader
    check_error("""
struct VIn { pos: vec3 }
struct VOut { clip_pos: vec4 }
struct GoodU { mvp: mat4 }
struct BadU { color: vec3 }
@vertex fn vs(v: VIn, u: GoodU) -> VOut { return VOut { clip_pos: u.mvp * vec4(v.pos.x, v.pos.y, v.pos.z, 1.0) }; }
@fragment fn fs(i: VOut, u: GoodU) -> vec4 { return vec4(1.0, 1.0, 1.0, 1.0); }
shader S { vertex: vs, fragment: fs }
fn main() -> i32 {
    let b = BadU { color: vec3(1.0, 0.0, 0.0) };
    gfx.use_shader(S, b);
    return 0;
}
""", "E0408", "mismatched uniform struct")

    # 4. Compile-time error E0403: mismatched @vertex output vs @fragment input
    check_error("""
struct VIn { pos: vec3 }
struct VOutA { clip_pos: vec4, uv: vec2 }
struct VOutB { clip_pos: vec4, color: vec3 }
@vertex fn vs(v: VIn) -> VOutA { return VOutA { clip_pos: vec4(0.0, 0.0, 0.0, 1.0), uv: vec2(0.0, 0.0) }; }
@fragment fn fs(i: VOutB) -> vec4 { return vec4(1.0, 1.0, 1.0, 1.0); }
shader S { vertex: vs, fragment: fs }
fn main() -> i32 { return 0; }
""", "E0403", "stage varying mismatch")

    # 5. Compile-time error E0404: missing clip_pos: vec4 in @vertex return struct
    check_error("""
struct VIn { pos: vec3 }
struct NoClip { uv: vec2 }
@vertex fn vs(v: VIn) -> NoClip { return NoClip { uv: vec2(0.0, 0.0) }; }
@fragment fn fs(i: NoClip) -> vec4 { return vec4(1.0, 1.0, 1.0, 1.0); }
shader S { vertex: vs, fragment: fs }
fn main() -> i32 { return 0; }
""", "E0404", "missing clip_pos")

    # 6. Compile-time error E0407: non-GPU field type (str) in uniform struct
    check_error("""
struct VIn { pos: vec3 }
struct VOut { clip_pos: vec4 }
struct BadFieldU { label: str }
@vertex fn vs(v: VIn, u: BadFieldU) -> VOut { return VOut { clip_pos: vec4(0.0, 0.0, 0.0, 1.0) }; }
@fragment fn fs(i: VOut, u: BadFieldU) -> vec4 { return vec4(1.0, 1.0, 1.0, 1.0); }
shader S { vertex: vs, fragment: fs }
fn main() -> i32 { return 0; }
""", "E0407", "non-GPU field type")

    print("PASS: CADL v15B (unified @vertex/@fragment, GLSL 330/ES300, gfx.use_shader & E0403/E0404/E0407/E0408)")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""CADL v15C Verification Suite: @persist Hot-Reload Schema Evolution, Time-Travel Rewind, #line & --profile."""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
EXE = os.path.join(ROOT, "cadlc_native.exe" if os.name == "nt" else "cadlc_native")
TEST_FILE = os.path.join(ROOT, "tests", "24_v15_persist_debug", "test_v15c_persist_rewind.cadl")


def run(cmd, cwd=ROOT, expect_ok=True):
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if expect_ok and res.returncode != 0:
        print(f"FAIL: {' '.join(cmd)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        sys.exit(1)
    return res


def main():
    if not os.path.exists(EXE):
        print(f"FAIL: {EXE} not found.")
        sys.exit(1)

    # 1. Run @persist + rewind + --profile end-to-end
    r1 = run([EXE, "run", TEST_FILE, "--profile"])
    assert "PASS: v15C @persist save/load, time-travel rewind & 16.6ms profiler" in r1.stdout, r1.stdout
    assert "[cadl-profile] 16.6ms Frame Budget" in r1.stdout, r1.stdout
    assert "zone physics" in r1.stdout and "zone render" in r1.stdout, r1.stdout

    with tempfile.TemporaryDirectory() as td:
        # 2. Verify emitted C99 has #line directives and DLL hot-reload export/import glue
        c_out = os.path.join(td, "v15c.c")
        run([EXE, "emit-c", TEST_FILE, "-o", c_out])
        c_src = open(c_out, "r", encoding="utf-8").read()
        assert '#line ' in c_src and 'test_v15c_persist_rewind.cadl"' in c_src, "Missing #line directives"
        assert "cadl_persist_GameState_export(" in c_src, "Missing DLL export glue"
        assert "cadl_persist_GameState_import(" in c_src, "Missing DLL import glue"

        # 3. Live hot-reload schema evolution test:
        #    v1 saves { score, health, player_pos, player_name }
        #    v2 reorders fields, drops `health`, adds `combo = 7` and `boost = 2.5`
        state_bin = os.path.join(td, "hot_reload_state.bin").replace("\\", "/")
        v1_cadl = os.path.join(td, "v1.cadl")
        v2_cadl = os.path.join(td, "v2.cadl")
        with open(v1_cadl, "w", encoding="utf-8") as f:
            f.write(f"""
@persist
struct GameState {{
    score: i32,
    health: f32,
    player_pos: vec3,
    player_name: str
}}
fn main() -> i32 {{
    let s = GameState {{
        score: 420,
        health: 88.5,
        player_pos: vec3(3.0, 4.0, 5.0),
        player_name: "Hero"
    }};
    assert(s.save("{state_bin}"), "v1 save");
    return 0;
}}
""")
        with open(v2_cadl, "w", encoding="utf-8") as f:
            f.write(f"""
@persist
struct GameState {{
    combo: i32,
    player_name: str,
    player_pos: vec3,
    boost: f32,
    score: i32
}}
fn main() -> i32 {{
    let s = GameState {{
        combo: 7,
        player_name: "",
        player_pos: vec3(0.0, 0.0, 0.0),
        boost: 2.5,
        score: 0
    }};
    assert(s.load("{state_bin}"), "v2 schema-evolved load");
    assert(s.score == 420, "preserved reordered score");
    assert(fabs(s.player_pos.z - 5.0) < 0.01, "preserved reordered vec3");
    assert(str_eq(s.player_name, "Hero"), "preserved reordered str");
    assert(s.combo == 7 && fabs(s.boost - 2.5) < 0.01, "new fields kept defaults");
    println("PASS: schema evolution");
    return 0;
}}
""")
        run([EXE, "run", v1_cadl, "--no-cache"])
        r_v2 = run([EXE, "run", v2_cadl, "--no-cache"])
        assert "PASS: schema evolution" in r_v2.stdout, r_v2.stdout

        # 4. Compile-time E0410 check for unsupported field type in @persist struct
        bad_cadl = os.path.join(td, "bad_persist.cadl")
        with open(bad_cadl, "w", encoding="utf-8") as f:
            f.write("@persist\nstruct Bad { items: vec<i32> }\nfn main() -> i32 { return 0; }\n")
        r_bad = run([EXE, "check", bad_cadl], expect_ok=False)
        out_bad = r_bad.stdout + r_bad.stderr
        assert r_bad.returncode != 0 and "E0410" in out_bad, out_bad

    print("PASS: CADL v15C (@persist schema evolution, rewind ring, #line directives, --profile & E0410)")


if __name__ == "__main__":
    main()

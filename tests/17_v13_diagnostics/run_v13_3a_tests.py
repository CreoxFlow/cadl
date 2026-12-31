#!/usr/bin/env python3
"""CADL v13 Phase 3A: Rustc-Grade Diagnostics Snapshot & Zero-GCC-Leak Test Suite."""
import os
import re
import subprocess
import sys
import tempfile


GCC_LEAK_PATTERNS = [
    "gcc:",
    "clang:",
    "cc1:",
    "collect2:",
    "ld:",
    "undefined reference",
    "incompatible types",
    "lvalue required",
    "incomplete type",
    "redefinition of",
    "undeclared (first use",
    "invalid operands to binary",
    "duplicate member",
    "out.c:",
]


def cadlc_cmd(cadlc_path: str, *args: str):
    if cadlc_path.endswith(".py"):
        return [sys.executable, cadlc_path] + list(args)
    return [cadlc_path] + list(args)


def run_build(cadlc: str, src_code: str, tmpdir: str, name: str):
    src_path = os.path.join(tmpdir, f"{name}.cadl")
    out_bin = os.path.join(tmpdir, f"{name}.bin")
    with open(src_path, "w", encoding="utf-8") as f:
        f.write(src_code)
    p = subprocess.run(
        cadlc_cmd(cadlc, "build", src_path, "-o", out_bin, "--no-cache"),
        cwd=tmpdir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return p.returncode, p.stdout, src_path


CASES = [
    # --- Lexer diagnostics ---
    (
        "lex_unexpected_char_at",
        "fn main() -> i32 {\n    @let x = 1;\n    return 0;\n}\n",
        "E0001",
        ":2:5",
        ["^ unexpected character", "help:"],
    ),
    (
        "lex_unexpected_char_hash",
        "fn main() -> i32 {\n    # comment\n    return 0;\n}\n",
        "E0001",
        ":2:5",
        ["^", "//"],
    ),
    (
        "lex_unterminated_string",
        'fn main() -> i32 {\n    let s = "hello world\n    return 0;\n}\n',
        "E0002",
        ":2:13",
        ["^^^^^^^^^^^^", "missing closing quote", "help:"],
    ),
    (
        "lex_empty_fstring_interp",
        'fn main() -> i32 {\n    let s = f"val = {}";\n    return 0;\n}\n',
        "E0002",
        ":2:13",
        ["^", "empty interpolation", "help:"],
    ),
    (
        "lex_zero_array_len",
        "fn main() -> i32 {\n    let a: [i32; 0] = [0; 1];\n    return 0;\n}\n",
        "E0003",
        ":2:18",
        ["^ must be > 0", "help:"],
    ),
    # --- Parser diagnostics ---
    (
        "parse_top_level_def",
        "def foo() -> i32 {\n    return 1;\n}\n",
        "E0010",
        ":1:1",
        ["^^^", "Use 'fn'", "help:"],
    ),
    (
        "parse_top_level_class",
        "class Player {\n    hp: i32\n}\n",
        "E0010",
        ":1:1",
        ["^^^^^", "Use 'struct'", "help:"],
    ),
    (
        "parse_missing_semi_or_paren",
        "fn main() -> i32 {\n    let x = (1 + 2;\n    return x;\n}\n",
        "E0011",
        ":2:19",
        ["^ expected ')'", "help:"],
    ),
    (
        "parse_invalid_pub",
        "pub impl Foo {}\n",
        "E0012",
        ":1:1",
        ["^", "invalid 'pub' placement", "help:"],
    ),
    (
        "parse_positional_after_named",
        "fn add(a: i32, b: i32) -> i32 { return a + b; }\nfn main() -> i32 {\n    let r = add(a: 1, 2);\n    return r;\n}\n",
        "E0012",
        ":3:23",
        ["^", "positional argument after named argument", "help:"],
    ),
    # --- Duplicate & Module diagnostics ---
    (
        "dup_function_multispan",
        "fn helper() -> i32 { return 1; }\nfn helper() -> i32 { return 2; }\nfn main() -> i32 { return helper(); }\n",
        "E0104",
        ":2:4",
        ["previous definition of function 'helper' here", "redefined here", "help:"],
    ),
    (
        "dup_struct_field",
        "struct Pt {\n    x: i32,\n    x: f32\n}\nfn main() -> i32 { return 0; }\n",
        "E0104",
        ":1:",
        ["Duplicate field 'x'", "help:"],
    ),
    (
        "dup_fn_param",
        "fn bad(x: i32, x: i32) -> i32 { return x; }\nfn main() -> i32 { return bad(1, 2); }\n",
        "E0104",
        ":1:",
        ["Duplicate parameter 'x'", "help:"],
    ),
    # --- Name resolution & fuzzy fix-its ---
    (
        "undef_var_fuzzy",
        "fn main() -> i32 {\n    let counter = 10;\n    return countr;\n}\n",
        "E0201",
        ":3:12",
        ["^^^^^^", "Did you mean 'counter'?", "help:"],
    ),
    (
        "undef_fn_fuzzy",
        "fn compute_score(x: i32) -> i32 { return x; }\nfn main() -> i32 {\n    return compute_scor(5);\n}\n",
        "E0202",
        ":3:",
        ["Undefined function 'compute_scor'", "help:"],
    ),
    (
        "undef_type_c_alias",
        "fn main() -> i32 {\n    let x: int = 5;\n    return x;\n}\n",
        "E0203",
        ":2:",
        ["Unknown type 'int'", "Did you mean 'i32'?", "help:"],
    ),
    (
        "undef_struct_field_fuzzy",
        "struct Hero {\n    health: i32,\n    mana: i32\n}\nfn main() -> i32 {\n    let h = Hero { health: 100, mana: 50 };\n    return h.helth;\n}\n",
        "E0204",
        ":7:14",
        ["^^^^^", "Did you mean '.health'?", "help:"],
    ),
    (
        "unknown_loop_label",
        "fn main() -> i32 {\n    for i in 0..5 {\n        break 'nope;\n    }\n    return 0;\n}\n",
        "E0207",
        ":3:9",
        ["^^^^^", "Unknown loop label", "help:"],
    ),
    # --- Typechecker & zero-GCC-leak guards ---
    (
        "type_mismatch_let_conversion",
        'fn main() -> i32 {\n    let x: i32 = "42";\n    return x;\n}\n',
        "E0301",
        ":2:18",
        ["^^^^", "expected 'i32', found 'str'", "parse_i32"],
    ),
    (
        "type_void_binding",
        "fn say_hi() { println(\"hi\"); }\nfn main() -> i32 {\n    let x = say_hi();\n    return 0;\n}\n",
        "E0301",
        ":3:13",
        ["^^^^^^", "void", "help:"],
    ),
    (
        "arity_mismatch",
        "fn add(a: i32, b: i32) -> i32 { return a + b; }\nfn main() -> i32 {\n    return add(1);\n}\n",
        "E0302",
        ":3:",
        ["^"],
    ),
    (
        "float_modulo_no_gcc_leak",
        "fn main() -> i32 {\n    let x: f32 = 5.5 % 2.0;\n    return 0;\n}\n",
        "E0303",
        ":2:22",
        ["^", "fmod", "help:"],
    ),
    (
        "bitwise_on_float_no_gcc_leak",
        "fn main() -> i32 {\n    let x = 1.5 << 2;\n    return 0;\n}\n",
        "E0303",
        ":2:",
        ["Bitwise operator", "^"],
    ),
    (
        "struct_eq_without_impl_no_gcc_leak",
        "struct Pt { x: i32, y: i32 }\nfn main() -> i32 {\n    let a = Pt { x: 1, y: 2 };\n    let b = Pt { x: 1, y: 2 };\n    if a == b { return 1; }\n    return 0;\n}\n",
        "E0303",
        ":5:10",
        ["^^", "impl Eq for Pt", "help:"],
    ),
    (
        "str_plus_i32_hint",
        'fn main() -> i32 {\n    let s = "hp: " + 100;\n    return 0;\n}\n',
        "E0303",
        ":2:20",
        ["^", "to_str", "help:"],
    ),
    (
        "non_exhaustive_match",
        "fn main() -> i32 {\n    let x: Option<i32> = Some(5);\n    match x {\n        Some(v) => { println(v); }\n    }\n    return 0;\n}\n",
        "E0304",
        ":3:",
        ["Non-exhaustive", "None", "^"],
    ),
    (
        "try_in_non_result_fn",
        "fn get() -> Option<i32> { return Some(1); }\nfn main() -> i32 {\n    let v = get()?;\n    return v;\n}\n",
        "E0305",
        ":3:",
        ["^"],
    ),
    (
        "break_outside_loop",
        "fn main() -> i32 {\n    break;\n    return 0;\n}\n",
        "E0310",
        ":2:5",
        ["^^^^^", "cannot 'break' outside of a loop", "help:"],
    ),
    (
        "missing_main_entry",
        "fn helper() -> i32 { return 42; }\n",
        "E0312",
        "",
        ["Missing entry point 'fn main()'", "help:"],
    ),
    (
        "recursive_struct_no_gcc_leak",
        "struct Node {\n    val: i32,\n    next: Node\n}\nfn main() -> i32 { return 0; }\n",
        "E0314",
        ":1:",
        ["Recursive struct 'Node'", "Pool<Node>", "help:"],
    ),
    (
        "assign_to_const_no_gcc_leak",
        "const LIMIT: i32 = 10;\nfn main() -> i32 {\n    LIMIT = 20;\n    return LIMIT;\n}\n",
        "E0315",
        ":3:5",
        ["^^^^^", "immutable constant", "help:"],
    ),
    (
        "assign_to_non_lvalue_no_gcc_leak",
        "fn main() -> i32 {\n    (1 + 2) = 5;\n    return 0;\n}\n",
        "E0315",
        ":2:",
        ["Invalid assignment target", "^", "help:"],
    ),
    # --- OwnershipChecker multi-span diagnostics ---
    (
        "own_use_after_move_multispan",
        "fn main() -> i32 {\n    let v = vec<i32>();\n    v.push(1);\n    let v2 = v;\n    return v.len;\n}\n",
        "E0401",
        ":5:12",
        ["note: value was moved", "value used here after move", "help:"],
    ),
    (
        "own_use_after_free_multispan",
        "fn main() -> i32 {\n    let v = vec<i32>();\n    v.push(1);\n    v.free();\n    return v.len;\n}\n",
        "E0402",
        ":5:12",
        ["note: 'v' was freed here", "value used here after free", "help:"],
    ),
    (
        "own_double_free_multispan",
        "fn main() -> i32 {\n    let v = vec<i32>();\n    v.free();\n    v.free();\n    return 0;\n}\n",
        "E0403",
        ":4:5",
        ["note: 'v' was first freed here", "freed a second time here", "help:"],
    ),
    (
        "own_loop_move_outer_multispan",
        "fn main() -> i32 {\n    let v = vec<i32>();\n    for i in 0..3 {\n        let v2 = v;\n    }\n    return 0;\n}\n",
        "E0404",
        ":4:18",
        ["note: loop begins here", "value moved inside loop iteration", "help:"],
    ),
    (
        "own_stack_escape",
        "fn bad() -> ptr {\n    let x: i32 = 42;\n    return &x;\n}\nfn main() -> i32 { return 0; }\n",
        "E0406",
        ":3:",
        ["returns reference to local variable", "Pool<T>", "help:"],
    ),
    (
        "own_spawn_capture_non_send_multispan",
        "fn main() -> i32 {\n    let v = vec<i32>();\n    let t = spawn {\n        v.push(1);\n        return 0;\n    };\n    t.join();\n    return 0;\n}\n",
        "E0408",
        ":4:9",
        ["note: task spawned here", "non-Send value 'v' captured here", "help:"],
    ),
    (
        "own_send_closed_chan_multispan",
        "fn main() -> i32 {\n    let ch = chan<i32>(4);\n    ch.close();\n    ch.send(1);\n    return 0;\n}\n",
        "E0409",
        ":4:5",
        ["note: channel 'ch' was closed here", "send on closed channel", "help:"],
    ),
]


def main():
    cadlc = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "bin", "cadlc.py")
    )
    passed = 0
    failed = 0

    with tempfile.TemporaryDirectory(prefix="cadl_v13_3a_") as td:
        for name, src_code, exp_code, exp_loc, exp_substrings in CASES:
            rc, out, _ = run_build(cadlc, src_code, td, name)
            errs = []
            if rc == 0:
                errs.append("expected non-zero exit code, got 0")
            if f"error[{exp_code}]:" not in out:
                errs.append(f"missing 'error[{exp_code}]:'")
            if exp_loc and exp_loc not in out:
                errs.append(f"missing span location '{exp_loc}'")
            for sub in exp_substrings:
                if sub not in out:
                    errs.append(f"missing expected diagnostic fragment {sub!r}")
            for leak in GCC_LEAK_PATTERNS:
                if leak in out:
                    errs.append(f"RAW GCC ERROR LEAKED: found {leak!r}")
            if errs:
                failed += 1
                print(f"  [FAIL] {name}: {'; '.join(errs)}")
                print("  --- actual output ---")
                for ln in out.splitlines()[:18]:
                    print(f"    {ln}")
            else:
                passed += 1
                print(f"  [PASS] {name:<42s} [{exp_code}]")

    print(f"\nPhase 3A Diagnostics Snapshot Suite: {passed} passed, {failed} failed ({len(CASES)} total)")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""CADL v16A Verification Suite: MSVC/Clang C99 Parity, @export C ABI, --dll/--static & C++17 Host Link."""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
IS_WIN = (os.name == "nt")
CADLC = os.path.join(ROOT, "cadlc_native.exe" if IS_WIN else "cadlc_native")
SIM_LIB = os.path.join(os.path.dirname(__file__), "sim_lib.cadl")


def run(cmd, cwd=ROOT, expect_ok=True):
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if expect_ok and res.returncode != 0:
        print(f"FAIL: {' '.join(cmd)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        sys.exit(1)
    return res


def main():
    if not os.path.isfile(CADLC):
        print(f"FAIL: cadlc_native not found at {CADLC}")
        sys.exit(1)

    with tempfile.TemporaryDirectory(prefix="cadl_v16a_", ignore_cleanup_errors=True) as td:
        # 1. Verify emit-header generates valid extern "C" header
        res_hdr = run([CADLC, "emit-header", SIM_LIB], cwd=td)
        hdr = res_hdr.stdout
        for needle in (
            'extern "C"',
            "typedef struct SimState",
            "CADL_API SimState sim_make_state(",
            "CADL_API SimState sim_advance(",
            "CADL_API float sim_vec_dot(",
            "CADL_API float sim_soa_checksum(",
            "cadl_persist_SimState_export(",
            "cadl_persist_SimState_import(",
        ):
            assert needle in hdr, f"Missing '{needle}' in generated C header:\n{hdr}"

        # 2. Verify emit-c uses MSVC/Clang-safe macros (zero raw '#pragma GCC ivdep')
        c_out = os.path.join(td, "sim_lib.c")
        run([CADLC, "emit-c", SIM_LIB, "-o", c_out], cwd=td)
        c_src = open(c_out).read()
        for needle in ("CADL_RESTRICT", "CADL_IVDEP", "CADL_EXPORT", "#ifdef _MSC_VER"):
            assert needle in c_src, f"Missing '{needle}' in emitted C99"
        assert "#pragma GCC ivdep" not in c_src, "Raw GCC-only #pragma GCC ivdep leaked into emitted C"
        assert "int main(" not in c_src, "Library without fn main() should not emit int main()"

        # 3. Build --dll and --static libraries + headers
        dll_name = "sim_lib.dll" if IS_WIN else "libsim_lib.so"
        lib_name = "sim_lib.lib" if IS_WIN else "libsim_lib.a"
        dll_path = os.path.join(td, dll_name)
        lib_path = os.path.join(td, lib_name)
        run([CADLC, "build", "--dll", SIM_LIB, "-o", dll_path], cwd=td)
        run([CADLC, "build", "--static", SIM_LIB, "-o", lib_path], cwd=td)
        assert os.path.isfile(dll_path), f"Missing DLL: {dll_path}"
        assert os.path.isfile(lib_path), f"Missing static lib: {lib_path}"
        hdr_path = os.path.join(td, os.path.splitext(lib_name)[0] + ".h")
        assert os.path.isfile(hdr_path), f"Missing auto-generated header: {hdr_path}"

        # 4. Link from a real C++17 host program (simulating Unreal Engine C++!)
        cpp_host = os.path.join(td, "ue_host.cpp")
        open(cpp_host, "w").write(f'''
#include <cstdio>
#include <cstdlib>
#include <cmath>
#include "{os.path.basename(hdr_path)}"

int main() {{
    SimState st = sim_make_state(10, 1.0f, 2.0f, 3.0f, 100.0f);
    st = sim_advance(st, 0.5f);
    if (st.tick != 11) return 1;
    if (fabsf(st.pos.x - 2.0f) > 1e-4f || fabsf(st.energy - 99.875f) > 1e-4f) return 2;

    cadl_vec3 a = {{1.0f, 2.0f, 3.0f}};
    cadl_vec3 b = {{4.0f, 5.0f, 6.0f}};
    float d = sim_vec_dot(a, b);
    if (fabsf(d - 32.0f) > 1e-4f) return 3;

    float chk = sim_soa_checksum(256, 0.016f);
    if (!(chk > 3000.0f)) return 4;

    // Test @persist binary export/import round-trip (as Unreal PIE hot-reload uses!)
    uint8_t *blob = nullptr;
    int32_t blob_len = 0;
    cadl_persist_SimState_export(&st, &blob, &blob_len);
    if (!blob || blob_len <= 0) return 5;

    SimState restored = sim_make_state(0, 0.0f, 0.0f, 0.0f, 0.0f);
    bool ok = cadl_persist_SimState_import(&restored, blob, blob_len);
    free(blob);
    if (!ok || restored.tick != 11 || fabsf(restored.pos.x - 2.0f) > 1e-4f) return 6;

    printf("CPP_HOST_OK tick=%d dot=%.1f soa=%.1f blob=%d\\n", restored.tick, d, chk, blob_len);
    return 0;
}}
''')
        host_bin = os.path.join(td, "ue_host.exe" if IS_WIN else "ue_host")
        cc_env = os.environ.get("CADL_CC", "").lower()
        if IS_WIN and (cc_env == "cl" or cc_env.endswith("cl.exe")):
            cmd = ["cl", "/nologo", "/std:c++17", "/EHsc", "/O2", f"/I{td}", cpp_host, lib_path, f"/Fe:{host_bin}"]
        else:
            cxx = "g++"
            cmd = [cxx, "-std=c++17", "-O2", f"-I{td}", cpp_host, lib_path, "-o", host_bin]
            if not IS_WIN:
                cmd.append("-lm")
        run(cmd, cwd=td)
        out_host = run([host_bin], cwd=td).stdout.strip()
        assert "CPP_HOST_OK tick=11 dot=32.0" in out_host, f"Unexpected C++ host output: {out_host}"

        # 5. Dynamic DLL load check on Linux (dlopen) / Windows (ctypes.CDLL)
        import ctypes
        cdll = ctypes.CDLL(dll_path)
        cdll.sim_soa_checksum.argtypes = [ctypes.c_int32, ctypes.c_float]
        cdll.sim_soa_checksum.restype = ctypes.c_float
        dll_chk = cdll.sim_soa_checksum(256, 0.016)
        assert dll_chk > 3000.0, f"DLL call returned unexpected checksum: {dll_chk}"
        if IS_WIN:
            ctypes.windll.kernel32.FreeLibrary(ctypes.c_void_p(cdll._handle))

        # 6. Verify E0420 compile-time ABI guard rejects non-C-safe @export signatures
        bad_cadl = os.path.join(td, "bad_export.cadl")
        open(bad_cadl, "w").write('''
@export
fn bad_fn(items: vec<i32>) -> i32 {
    return items.len;
}
''')
        res_bad = run([CADLC, "check", bad_cadl], cwd=td, expect_ok=False)
        combined = res_bad.stdout + res_bad.stderr
        assert "E0420" in combined, f"Expected E0420 ABI error, got:\n{combined}"

    print(f"PASS: CADL v16A (MSVC/Clang C99 parity, @export/@repr(C), --dll/--static, C++17 host + @persist reload & E0420)")


if __name__ == "__main__":
    main()

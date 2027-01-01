#!/usr/bin/env python3
"""CADL v16B Verification Suite — Unreal Engine 5 Bridge & HLSL/.usf Backend."""

import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IS_WIN = platform.system() == "Windows"
CADLC = ROOT / ("cadlc_native.exe" if IS_WIN else "cadlc_native")
SIM_SRC = Path(__file__).resolve().parent / "ue_swarm_sim.cadl"


def run(cmd, cwd=ROOT):
    res = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
    if res.returncode != 0:
        raise AssertionError(
            f"Command failed ({res.returncode}): {' '.join(map(str, cmd))}\n"
            f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )
    return res


def free_cdll(lib):
    if lib is None:
        return
    if IS_WIN:
        kernel32 = ctypes.windll.kernel32
        kernel32.FreeLibrary.argtypes = [ctypes.c_void_p]
        kernel32.FreeLibrary.restype = ctypes.c_int
        kernel32.FreeLibrary(ctypes.c_void_p(lib._handle))


class SwarmStateV1(ctypes.Structure):
    _fields_ = [
        ("frame", ctypes.c_int32),
        ("wind", ctypes.c_float),
        ("energy", ctypes.c_float),
    ]


class SwarmStateV2(ctypes.Structure):
    # Reordered fields + newly added gravity field to test schema evolution!
    _fields_ = [
        ("energy", ctypes.c_float),
        ("gravity", ctypes.c_float),
        ("frame", ctypes.c_int32),
        ("wind", ctypes.c_float),
    ]


def main():
    assert CADLC.exists(), f"Missing native compiler: {CADLC}"
    print("[v16B] Testing Unreal Engine 5 Bridge (cadlc build --unreal) & HLSL/.usf Backend...")

    with tempfile.TemporaryDirectory(prefix="cadl_v16b_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        plugin_dir = td_path / "MyUEProject" / "Plugins" / "CadlBridge"

        # 1. Build complete UE5 Plugin
        res = run([str(CADLC), "build", "--unreal", str(SIM_SRC), "--out", str(plugin_dir)])
        print("  [OK] cadlc build --unreal:", res.stdout.strip())

        # Validate CadlBridge.uplugin JSON
        uplugin_path = plugin_dir / "CadlBridge.uplugin"
        assert uplugin_path.exists(), "Missing CadlBridge.uplugin"
        uplugin = json.loads(uplugin_path.read_text(encoding="utf-8"))
        assert uplugin["FileVersion"] == 3
        assert uplugin["Modules"][0]["Name"] == "CadlBridge"
        assert uplugin["Modules"][0]["LoadingPhase"] == "PreDefault"

        # Validate CadlBridge.Build.cs
        build_cs = (plugin_dir / "Source" / "CadlBridge" / "CadlBridge.Build.cs").read_text(encoding="utf-8")
        assert "ThirdParty" in build_cs and "RuntimeDependencies.Add" in build_cs

        # Validate C ABI Header
        hdr_path = plugin_dir / "Source" / "CadlBridge" / "ThirdParty" / "Cadl" / "ue_swarm_sim.h"
        assert hdr_path.exists(), "Missing ThirdParty/Cadl/ue_swarm_sim.h"
        hdr_txt = hdr_path.read_text(encoding="utf-8")
        assert 'extern "C"' in hdr_txt
        assert "swarm_tick_energy" in hdr_txt
        assert "cadl_persist_SwarmState_export" in hdr_txt
        assert "cadl_persist_SwarmState_import" in hdr_txt

        # Validate UE5 Module & Console Command
        mod_cpp = (plugin_dir / "Source" / "CadlBridge" / "Private" / "CadlBridgeModule.cpp").read_text(encoding="utf-8")
        assert "IMPLEMENT_MODULE(FCadlBridgeModule, CadlBridge)" in mod_cpp
        assert "AddShaderSourceDirectoryMapping" in mod_cpp
        assert 'TEXT("Cadl.Rewind")' in mod_cpp

        # Validate UCadlSimulationComponent
        comp_h = (plugin_dir / "Source" / "CadlBridge" / "Public" / "CadlSimulationComponent.h").read_text(encoding="utf-8")
        comp_cpp = (plugin_dir / "Source" / "CadlBridge" / "Private" / "CadlSimulationComponent.cpp").read_text(encoding="utf-8")
        assert "class CADLBRIDGE_API UCadlSimulationComponent : public UActorComponent" in comp_h
        assert "RewindFrames(int32 Steps)" in comp_h
        assert "ForceReloadDll()" in comp_h
        assert "FPlatformProcess::GetDllHandle" in comp_cpp
        assert "cadl_persist_SwarmState_export" in comp_cpp
        assert "cadl_persist_SwarmState_import" in comp_cpp

        # Validate UCadlBlueprintLibrary
        bp_h = (plugin_dir / "Source" / "CadlBridge" / "Public" / "CadlBlueprintLibrary.h").read_text(encoding="utf-8")
        bp_cpp = (plugin_dir / "Source" / "CadlBridge" / "Private" / "CadlBlueprintLibrary.cpp").read_text(encoding="utf-8")
        assert "UFUNCTION(BlueprintCallable" in bp_h
        assert "Cadl_swarm_tick_energy(float energy, float wind, float dt)" in bp_h
        assert "Cadl_swarm_wind_impulse(FVector pos, float wind)" in bp_h
        assert "Cadl_swarm_banner()" in bp_h
        assert "Comp->Fn_swarm_tick_energy" in bp_cpp
        assert "FVector(_r.x, _r.y, _r.z)" in bp_cpp

        # Validate Auto-Generated .usf Shader
        usf_path = plugin_dir / "Shaders" / "Private" / "SwarmGlow.usf"
        assert usf_path.exists(), "Missing Shaders/Private/SwarmGlow.usf"
        usf_txt = usf_path.read_text(encoding="utf-8")
        assert '#include "/Engine/Public/Platform.ush"' in usf_txt
        assert "cbuffer CadlUniforms : register(b0)" in usf_txt
        assert "SV_POSITION" in usf_txt
        assert "SV_Target" in usf_txt
        assert "mul(" in usf_txt
        assert "lerp(" in usf_txt
        print("  [OK] Validated UE5 plugin structure (.uplugin, .Build.cs, C++ headers/sources, Blueprint nodes, .usf)")

        # 2. Validate CLI emit-hlsl & emit-hlsl --usf
        hlsl_res = run([str(CADLC), "emit-hlsl", str(SIM_SRC)])
        assert "VSMain(VSInput Input)" in hlsl_res.stdout
        assert "PSMain(PSInput Input) : SV_Target" in hlsl_res.stdout
        assert "mul(u_mvp, p4)" in hlsl_res.stdout
        assert "lerp(base, u_tint, 0.35)" in hlsl_res.stdout

        usf_res = run([str(CADLC), "emit-hlsl", str(SIM_SRC), "--usf"])
        assert '#include "/Engine/Public/Platform.ush"' in usf_res.stdout
        print("  [OK] Verified cadlc emit-hlsl & --usf shader output")

        # 3. Live Shadow-Copy DLL Hot-Reload + @persist Schema Evolution + Frame Rewind
        dll_v1 = plugin_dir / "Binaries" / ("Win64" if IS_WIN else "Linux") / (
            "ue_swarm_sim.dll" if IS_WIN else "libue_swarm_sim.so"
        )
        assert dll_v1.exists(), f"Missing compiled UE5 DLL: {dll_v1}"

        shadow_v1 = td_path / ("ue_swarm_sim_hot_1.dll" if IS_WIN else "libue_swarm_sim_hot_1.so")
        shutil.copy2(dll_v1, shadow_v1)

        lib1 = ctypes.CDLL(str(shadow_v1))
        try:
            lib1.swarm_tick_energy.argtypes = [ctypes.c_float, ctypes.c_float, ctypes.c_float]
            lib1.swarm_tick_energy.restype = ctypes.c_float
            lib1.cadl_persist_SwarmState_export.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.POINTER(ctypes.c_uint8)),
                ctypes.POINTER(ctypes.c_int32),
            ]
            lib1.cadl_persist_SwarmState_export.restype = None

            st1 = SwarmStateV1(frame=10, wind=3.5, energy=100.0)
            rewind_ring = []
            for step in range(3):
                st1.frame += 1
                st1.energy = lib1.swarm_tick_energy(st1.energy, st1.wind, 0.5)
                out_ptr = ctypes.POINTER(ctypes.c_uint8)()
                out_len = ctypes.c_int32(0)
                lib1.cadl_persist_SwarmState_export(ctypes.byref(st1), ctypes.byref(out_ptr), ctypes.byref(out_len))
                assert out_len.value > 0 and bool(out_ptr), "v1 persist export returned 0 bytes"
                rewind_ring.append(ctypes.string_at(out_ptr, out_len.value))

            # After 3 ticks: frame=13, energy = 100 + 3 * (3.5 * 0.5 * 2.0) = 110.5
            assert st1.frame == 13 and abs(st1.energy - 110.5) < 1e-4, f"Unexpected v1 state: {st1.frame}, {st1.energy}"
            latest_snap = rewind_ring[-1]
        finally:
            free_cdll(lib1)
            lib1 = None

        # Compile v2 CADL module with REORDERED @persist fields + NEW field + NEW gameplay formula
        sim_v2 = td_path / "ue_swarm_sim_v2.cadl"
        sim_v2.write_text(
            """
@persist
@export
@repr(C)
struct SwarmState {
    energy: f32,
    gravity: f32,
    frame: i32,
    wind: f32
}

@export
fn swarm_tick_energy(energy: f32, wind: f32, dt: f32) -> f32 {
    return energy + wind * dt * 10.0;
}
""",
            encoding="utf-8",
        )
        dll_v2 = td_path / ("ue_swarm_sim_v2.dll" if IS_WIN else "libue_swarm_sim_v2.so")
        run([str(CADLC), "build", "--dll", str(sim_v2), "-o", str(dll_v2)])

        shadow_v2 = td_path / ("ue_swarm_sim_hot_2.dll" if IS_WIN else "libue_swarm_sim_hot_2.so")
        shutil.copy2(dll_v2, shadow_v2)

        lib2 = ctypes.CDLL(str(shadow_v2))
        try:
            lib2.swarm_tick_energy.argtypes = [ctypes.c_float, ctypes.c_float, ctypes.c_float]
            lib2.swarm_tick_energy.restype = ctypes.c_float
            lib2.cadl_persist_SwarmState_import.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32]
            lib2.cadl_persist_SwarmState_import.restype = ctypes.c_bool

            # Initialize v2 struct with new field default gravity=9.81
            st2 = SwarmStateV2(energy=0.0, gravity=9.81, frame=0, wind=0.0)
            rc = lib2.cadl_persist_SwarmState_import(ctypes.byref(st2), latest_snap, len(latest_snap))
            assert rc is True, f"v2 persist import failed: {rc}"

            # Verify all 3 v1 fields survived reordering AND new gravity field stayed 9.81!
            assert st2.frame == 13, f"Expected frame=13, got {st2.frame}"
            assert abs(st2.wind - 3.5) < 1e-4, f"Expected wind=3.5, got {st2.wind}"
            assert abs(st2.energy - 110.5) < 1e-4, f"Expected energy=110.5, got {st2.energy}"
            assert abs(st2.gravity - 9.81) < 1e-4, f"Expected new field gravity=9.81 preserved, got {st2.gravity}"

            # Verify new v2 formula runs live
            new_e = lib2.swarm_tick_energy(st2.energy, st2.wind, 0.5)
            assert abs(new_e - 128.0) < 1e-4, f"Expected v2 formula 128.0, got {new_e}"

            # Verify RewindFrames(2) restores frame 11 (rewind_ring[0]) cleanly into v2 struct!
            snap_old = rewind_ring[0]
            lib2.cadl_persist_SwarmState_import(ctypes.byref(st2), snap_old, len(snap_old))
            assert st2.frame == 11 and abs(st2.energy - 103.5) < 1e-4, f"Rewind failed: {st2.frame}, {st2.energy}"
        finally:
            free_cdll(lib2)
            lib2 = None

        print("  [OK] Shadow-copy DLL hot-reload + @persist schema evolution + frame rewind verified!")

    print("[v16B] ALL UNREAL ENGINE 5 BRIDGE & HLSL/.USF TESTS PASSED!")


if __name__ == "__main__":
    main()

# CADL v16.0.0 Flagship Showcase — Unreal Engine 5 Swarm Demo

Drives **100,000 auto-SIMD `soa_pool<Boid>` entities** into Unreal Engine 5's `UInstancedStaticMeshComponent`, with sub-second PIE DLL hot-reload (no Unreal Editor restarts) and hold-`R` frame rewind.

## Quickstart (3 Steps)

1. **Generate & build the UE5 plugin from CADL**:
   ```powershell
   .\cadlc_native.exe build --unreal examples\unreal_swarm_demo\swarm_100k.cadl --out "C:\Path\To\MyUE5Project\Plugins\CadlBridge"
   ```
2. **Drop `CadlSwarmActor.h` & `CadlSwarmActor.cpp`** into your UE5 project's `Source/<ProjectName>/` folder, regenerate project files, and place `ACadlSwarmActor` in your level (assign any small mesh like a cube or dart to `SwarmISM`).
3. **Press Play (PIE)**:
   - Edit `examples/unreal_swarm_demo/swarm_100k.cadl` and re-run Step 1 while PIE is running — `UCadlSimulationComponent` shadow-copies & swaps the DLL in <50 ms while preserving `@persist SwarmConfig`.
   - Hold **`R`** in PIE (or type `Cadl.Rewind 60` in the UE5 console) to scrub backwards through buffered simulation frames.

# CADL v15.0.0 — Peak Native 3D Game-Dev Edition

CADL v15.0.0 combines **first-class SIMD game math**, **auto-vectorized `soa_pool<T>`**, **unified CPU+GPU `@vertex`/`@fragment` shaders**, **`@persist` hot-reload with time-travel rewind**, **`#line` source mapping**, and a **built-in 16.6 ms `--profile` HUD** — all compiled by the self-hosted native `cadlc_native` compiler with zero-dependency bundled TinyCC fallback.

## Highlights

### 1. First-Class Game Math & Auto-SIMD `soa_pool<T>` (v15A)
- Built-in `vec2`, `vec3`, `vec4`, `mat4`, and `quat` value types with `+`, `-`, `*`, `/`, unary `-`, compound assignment, intrinsics (`dot`, `cross`, `normalize`, `lerp`, `length`, `length_sq`, `distance`, `clamp`), and compile-time checked GLSL-style swizzling (`.xz`, `.zyx`, `.rgb`, `E0204` on invalid components).
- `soa struct` + `soa_pool<T>` splits vector fields into 32-byte aligned `float * restrict` columns with `#pragma GCC ivdep` and `-O3` auto-SIMD.
- **Verified 1,000,000-particle 3D physics benchmark (60 frames, bit-identical checksum `118428561`)**: CADL v15 `soa_pool<Particle>` runs in **76.52 ms** — **9.35× faster than idiomatic C (`gcc -O3`) AoS (`715.26 ms`)**, **9.78× faster than CADL v14 AoS (`748.52 ms`)**, and within **1.09×** of hand-written C `-O3` SoA (`70.42 ms`).
- Native microsecond/millisecond timers (`time_us()`, `time_ms()`, `time_now()`) and `cadlc bench <file.cadl> [--runs N]`.

### 2. Unified CPU + GPU Shaders (v15B)
- Write `@vertex` and `@fragment` functions directly in `.cadl` using the exact same `vec3`/`mat4` and uniform `struct` definitions as your CPU code, paired via `shader MyShader { vertex: ..., fragment: ... }`.
- New `compiler_cadl/codegen_glsl.cadl` backend emits **both** **GLSL 330 core** (Desktop OpenGL) and **GLSL ES 300** (WebGL2 `--web`), inspectable via `cadlc emit-glsl <file.cadl> [--es300]`.
- Compile-time CPU↔GPU verification (`E0401`–`E0408`) catches mismatched vertex/fragment varyings, missing `clip_pos: vec4`, non-GPU field types, and mismatched uniform structs in `gfx.use_shader(MyShader, uniforms)` before you ever launch the game.

### 3. `@persist` Hot-Reload, Time-Travel Rewind & `--profile` (v15C)
- `@persist struct` auto-generates field-tagged binary serialization (`CPL1` + FNV-1a hashes + type tags) and DLL reload glue (`cadl_persist_<S>_export`/`import`). Adding, removing, or reordering fields during a live session preserves existing state safely (`E0410` catches non-serializable fields).
- Built-in `.save(path)`, `.load(path)`, and 256-slot time-travel ring buffer (`.snapshot()`, `.rewind(n)`, `.history_len()`, `.clear_history()`).
- `#line <line> "<file.cadl>"` source mapping in `codegen_c.cadl` + `cadlc run <file.cadl> --profile` 16.6 ms frame-budget breakdown and `cadl-gfx` HUD overlay.

### 4. *Sunlit Meadow v2* Showcase (v15D)
- `examples/sunlit_meadow_v2/sunlit_meadow_v2.cadl` combines **100,000 `soa_pool<MeadowParticle>`** fireflies/wind streaks/crystal shatters, **3 CADL-authored `@vertex`/`@fragment` shaders** (`MeadowSkyShader`, `MeadowWaterShader`, `CrystalShader`), **`@persist` hold-Backspace rewind + F5/F9 quick-save**, and the **`--profile` 16.6 ms frame-budget HUD**.

## Verification
All 8 self-hosting & regression suites pass cleanly:
- Stage-1 → Stage-2 → Stage-3 fixed-point self-hosting bootstrap
- `v14A` self-hosting parity + incremental cache
- `v14B` Web/WASM export
- `v14C` `cadl.toml` project & package system
- `v15A` first-class math, swizzles, auto-SIMD SoA & `bench`
- `v15B` unified `@vertex`/`@fragment` GLSL 330/ES300 & `gfx.use_shader`
- `v15C` `@persist` schema evolution, time-travel rewind, `#line` & `--profile`
- `v15D` *Sunlit Meadow v2* showcase (100k SoA particles, 3 shaders, rewind & `--profile`)

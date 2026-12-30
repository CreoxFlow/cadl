# CADL 3D Engine & HUD Reference

CADL ships with a built-in hardware-accelerated OpenGL 3D runtime, PBR shader pipeline, capsule physics controller, `.gltf`/`.glb` model loader, and anchored HUD toolkit.

## Window, Camera & PBR Shading
| Function | Description |
|---|---|
| `gl_open(title, w, h) -> bool` | Open an OpenGL 3D window |
| `gl_begin(r, g, b)` / `gl_end()` | Begin/end frame (auto-binds post-processing FBO when enabled) |
| `gl_camera(fov_deg, ex, ey, ez, tx, ty, tz)` | Perspective camera (`fov_deg` first, then eye and look-at target) |
| `gl_pbr_init() -> i32` | Initialize Cook-Torrance PBR shader with shadows, normal & roughness maps |
| `gl_pbr_use(id, cx, cy, cz, lx, ly, lz)` | Bind PBR shader with camera position & directional light |
| `gl_pbr_material(id, metallic, roughness, ao, shadow)` | Set PBR material parameters |
| `gl_point_light(slot, x, y, z, rgb, intensity, radius)` | Configure dynamic point light (`slot` 0..3) |
| `gl_tex_gen_brick_normal(size) -> i32` | Procedural tiling brick normal map |
| `gl_tex_gen_noise_roughness(size, min_r, max_r) -> i32` | Procedural tiling roughness map |
| `gl_tex_bind_normal(tex_id)` / `gl_tex_bind_roughness(tex_id)` | Bind PBR normal/roughness maps (`0` to unbind) |
| `gl_post_enable(strength, threshold, vignette)` / `gl_post_disable()` | Toggle FBO bloom + vignette post-processing pass |

## 3D Capsule Character Controller
- `gl_char_create(x, y, z, radius, height) -> i32`
- `gl_char_add_aabb(id, min_x, min_y, min_z, max_x, max_y, max_z)` — solid wall sliding + 0.45m step-up
- `gl_char_set_terrain(id, amp, freq, base_y)` — procedural terrain collision
- `gl_char_move(id, vx, vz, dt)` / `gl_char_jump(id, impulse) -> bool`
- `gl_char_x(id)`, `gl_char_y(id)`, `gl_char_z(id)`, `gl_char_vy(id)`, `gl_char_grounded(id)`

## Zero-Dependency glTF 2.0 (`.gltf` / `.glb`) Loader & Animation
- `gl_gltf_load(path) -> i32` — loads binary `.glb` or JSON `.gltf` (external `.bin` or embedded base64)
- `gl_gltf_draw(id, x, y, z, sx, sy, sz, rx, ry, rz, tint_rgb)` — rest-pose render
- `gl_gltf_draw_anim(id, time_sec, x, y, z, sx, sy, sz, rx, ry, rz, tint_rgb)` — looping keyframe TRS animation
- `gl_gltf_tris(id)`, `gl_gltf_nodes(id)`, `gl_gltf_anim_duration(id)`

## Anchored 9-Point HUD Widgets
Anchors `0..8`: `0` TL, `1` TC, `2` TR, `3` ML, `4` MC, `5` MR, `6` BL, `7` BC, `8` BR.
- `gl_hud_begin()` / `gl_hud_end()`
- `gl_hud_anchor_x(anchor, ox)` / `gl_hud_anchor_y(anchor, oy)`
- `gl_hud_bar(anchor, ox, oy, w, h, val, max_val, fill_rgb, bg_rgb, label)`
- `gl_hud_crosshair(size, gap, thickness, rgb)`
- `gl_hud_minimap_begin(anchor, ox, oy, size, world_radius, px, pz, player_yaw)` + `gl_hud_minimap_blip(wx, wz, rgb, size)`
- `gl_hud_text_anchored(anchor, ox, oy, scale, rgb, text)`


## Skinned Skeletal glTF/GLB Animation (v10.0.0)

CADL's built-in glTF 2.0 / GLB loader supports full CPU linear-blend skinning:

- Parses `JOINTS_0`, `WEIGHTS_0`, `skins`, and `MAT4` `inverseBindMatrices`.
- Evaluates hierarchical joint transforms per frame with smooth keyframe interpolation.
- See `examples/08_skinned_gltf_raycast_ui/demo_v104_3d_ui_raycast.cadl` for a complete interactive example.

## 3D Raycast Picking

Pick 3D scene objects directly from screen coordinates or explicit world rays:

- `ray_from_screen(mx, my)` — unprojects screen pixel coordinates through the active 3D camera.
- `ray_set(ox, oy, oz, dx, dy, dz)` — sets an explicit world-space ray.
- `ray_hit_sphere(cx, cy, cz, radius)` — returns hit distance (`>= 0.0`) or `-1.0` on miss.
- `ray_hit_aabb(minx, miny, minz, maxx, maxy, maxz)` — axis-aligned bounding box intersection.
- `ray_hit_terrain(max_dist)` — ray-marched heightfield terrain intersection.

## Immediate-Mode UI Widgets

Overlay interactive debug panels, editors, or game menus directly over the 3D viewport:

```cadl
ui_begin();
ui_panel(16, 16, 260, 200, "Inspector");
ui_label(28, 48, "Animation Speed");
speed = ui_slider(28, 72, 220, "Speed", speed, 0.0, 3.0);
wireframe = ui_checkbox(28, 112, "Wireframe", wireframe);
if ui_button(28, 152, 120, 32, "Reset") {
    speed = 1.0;
}
ui_end();
```

Use `ui_wants_mouse()` to prevent 3D camera/raycast clicks from firing while interacting with UI controls.

## Live 3D Hot-Reload

Split your app into a host (`demo_3d_hot_host.cadl`) and a reloadable logic module (`demo_3d_hot_logic.cadl`), then run:

```bash
cadlc watch demo_3d_hot_logic.cadl --hot --host demo_3d_hot_host.cadl
```

Every save recompiles the shared library in ~55 ms and swaps it into the running 3D window while preserving live state via `hot_state_*`.
